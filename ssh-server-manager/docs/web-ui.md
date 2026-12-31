# The local web UI

```bash
hoploom web
```

The bundled React + TypeScript interface opens in your browser and is served
from loopback only. Its views are Hosts, host details, Files, Tags, Skill
Library, Plugins, Ports, Audit and Credentials. It replaces the former frontend and uses the same
local database, managed OpenSSH configuration and OS credential vault as the
CLI. No cloud service, CDN scripts, external fonts or Node.js runtime is needed
by an installed package.

## Launching and sessions

| Situation | Command |
|---|---|
| Normal use | `hoploom web` (`hoploom ui` is a compatible alias) |
| Enter credentials for a new host | `hoploom ui --credential ALIAS` |
| Fixed port | `hoploom ui --port 8422` |
| Browser cannot be opened automatically | `hoploom ui --no-open --url-file /path/to/private-url` |
| Check the managed UI | `hoploom ui --status` |
| Stop the managed UI | `hoploom ui --stop` |

The launcher picks a free port, prints only the port number, and opens a
single-use tokenized URL. The token never appears in terminal output. A
manually requested URL file is private and deleted when consumed or stopped.
`web` and `ui` share one lifecycle record; use an existing window when the
managed runtime is already active.

Browser sessions last 12 hours. The sidebar countdown uses the server's actual
`session.expires_at` and `server_time`; it does not assume a new 12-hour window
on every page load. A 401 shows a session-expired screen without replaying the
previous action. Launch a new session through the CLI when needed.

Host/Origin checks, same-site cookies, CSRF and strict content-security policy
apply to all views. Browser Back/Forward follows host and library selections
and may reopen a local dialog, but does not repeat a write, transfer, probe or
secret authorization. Secret fields are not saved in URLs, browser storage or
dialog-history metadata. Do not capture credential input, reveal views, launch
URLs, cookies or tokens in screenshots or browser traces.

## Activity and recovery

Use **More actions** on a row or open its details. **Run check** signs in
over SSH. **Browse files** reads the remote directory. **Connect** and
**Run command** show a command to review and copy into your terminal.
Copying is local. The terminal uses your saved route and identity. **Tunnels**
and **Audit** open local records scoped to the selected alias.

Press **/** to search, **F** to focus tag filters, **↓** to select a row and
**Enter** to open details. On a selected row, **B** browses files, **T**
checks SSH, **D** runs diagnosis, **E** edits metadata and **L** reviews tags.
**C** copies the connection command when details are visible. **Escape**
closes a dialog or leaves search. Under **Saved filters & recent hosts**,
save up to ten combinations of tag, status and grouping. Free text stays
out of browser storage. **Last check failed** includes older failed checks.

To replace tags, select up to 64 profiles, choose **Edit tags**, inspect
every before/after pair and confirm once. A changed alias, removed host or
changed tag list cancels the entire update. Refresh before trying again.
The result separates changed and unchanged profiles. A failed refresh
after saving or importing can be retried without submitting the change again.

An unchecked host has no result. Active checks show elapsed time and a
cancel control. Session counts include other work in the same session.
After cancellation, the client stops waiting immediately. An SSH check
may already have finished. Review the last heartbeat, last failure and
local audit before another request. A failed observation can leave an older
system snapshot on screen. Facts, Ports and Audit are labeled stale after
one minute. Check freshness is separate and lasts five minutes.

Audit filters include host, event group, time range and result.
**Unconfirmed** means no final result was recorded on that event.
An execution request and its exit code are separate events. A connection
request alone cannot establish success. **Review close** in Ports shows
the affected process and the command to preview before closing in a terminal.
See [recovery steps](security.md#recover-a-connection).

## Hosts and host details

![Hosts inventory using disposable fixture data](https://xiayh0107.github.io/hoploom/assets/ui-hosts.png)

Hosts shows aliases, cached system identity, latest saved check and latency,
endpoint, tags and credential metadata. Search and tag/status filters run over
the loaded inventory. Group by route or tag, select hosts for a bounded batch
check, and customize row actions. Hide details to conceal endpoint, username,
credential and notes in both displayed rows and search matches.

The **Heartbeat** column pairs the latest status with the time of the last
successful connection. Open **Connection → Last heartbeat** for the full
timestamp. Status expires after five minutes even while the page stays open.
**Run check** refreshes it. A refused connection can be unreachable from this
device, while a rejected credential or unknown host key is a failed check.
Use the status filter to find stale, unreachable or failed hosts separately.

After a failed SSH check, read the reason and suggested next step. Expand
**View diagnostic log** for the redacted details. Repeated warning lines
appear once. **Hide details** also hides the log. **Choose another host**
opens its saved details without attempting a connection.

**Slurm job required** means the compute node rejected access because the
account has no active job there. Check your allocation or use a login node.
The status filter and the yellow indicator identify these hosts separately.
This response clears any active offline alert without sending a recovery
notification or changing the last successful heartbeat.

For continuous updates open **Heartbeat · Off**. Select rows first to limit
monitoring to those profiles. With no rows selected the service includes
every saved host and future additions, even when a search filter is active.
Review the interval and timeout, then choose **Start heartbeat**. The worker
uses strict SSH checks and runs `true` with each host's configured login.
It keeps running when the browser closes. The Hosts page reads local
changes every two seconds while active and visible. Recent heartbeats show
the local time down to seconds. Returning to the tab fetches changes.

Open **Heartbeat** again for counts from the latest batch and paused hosts. Resolve
authentication or host-key failures, check affected jump hosts first and
use **Run check** to verify recovery. **Stop heartbeat** cancels monitoring
without clearing the last successful times. See [CLI controls](cli.md#background-heartbeats).

**Start at login** is off by default. Turn it on to resume monitoring when
you sign in to macOS, Linux or Windows. With the service running, it saves
that worker's hosts and schedule. Otherwise it saves the selection and
interval shown in the dialog. The switch shows the saved settings separately
so you can review them even after changing the selection. To replace them,
turn the switch off and back on with the desired settings. Starting and
stopping now leaves the [login setting](cli.md#start-at-login) unchanged.

#### Heartbeat settings for selected hosts

Open a host's **Connection → Heartbeat settings** or select up to 64 rows
in **Hosts** and click **Heartbeat settings**. In a batch, every field starts
on **Keep current**. Change just the fields you want to apply to everyone.

| Field | Choices |
| --- | --- |
| Heartbeat interval | **Custom** for 5–240 seconds, or **Default** for the worker's interval |
| Failure threshold | **Custom** for 1–30 consecutive network failures, or **Default** for the inventory threshold |
| Offline and recovery alerts | **On**, **Off** or **Default** for the inventory setting |
| Desktop notifications | **On**, **Off** or **Default**. Delivery also requires alerts on that host. |

For example, to alert after two failures without changing how often each host
is checked, set only **Failure threshold** to **Custom** and enter `2`.
Review each row under **After saving**. Choose **Save changes** for one host
or **Apply to … hosts** for a batch. **Reset to defaults** stages a reset of
all four fields for the selected hosts. Save to confirm or cancel to discard.

The running worker picks up edits, and the same overrides apply at the next
login. Saving never starts monitoring or adds a host to its scope. If a host
was removed or another client edited host settings, reopen the dialog to
review the changes. The failed batch leaves every selection untouched.

#### Offline and recovery alerts

Open **Hosts → Heartbeat → Alerts** and switch on **Offline & recovery alerts**.
Enter a whole number from 1 to 30 under **Consecutive failures** and click
**Apply**. The default is three. These controls set the inventory defaults.
Individual host settings take priority. Each monitored host has its own counter.
Switches save immediately and the next check uses the new settings. Use
**Monitoring** to start the service if needed.

A web notification appears once when the threshold is reached and once when
SSH succeeds again. Login and host key errors do not count toward an outage.
The alert count in the toolbar shows unresolved outages. **Recent alerts**
keeps up to 50 events with local timestamps. Reloading the page never replays
that history. Turning off alerts resets counters and unresolved outages on
hosts whose alerts become disabled. Hosts with alerts set to **On** keep notifying.

Opt in to **Desktop notifications** to show host aliases outside the browser
while the worker runs. Both switches start off. System notification permissions
and desktop support affect delivery. See [alert settings and platform support](cli.md#offline-and-recovery-alerts).

In host details, choose **Set as default** for future tasks or **Clear default**
to remove that preference. The **Default host** filter locates the saved choice.
After a failed check, **Choose another host** opens the selected profile
locally. It leaves the default alone and waits for your next action.
**Remove host…** explains which bindings, directories, tunnels and selections
will be removed. Approving removal leaves credentials and the remote machine
intact. A profile used as a jump host must be detached from its routes first.

For a [first connection](quickstart.md), **Import personal hosts** opens
an OpenSSH preview. **Add a GPU node** and **Connect through a bastion** open
the host editor. Use a trusted config only. A conflict is skipped unless you
explicitly select replacement. If the plan changes, preview again before
applying. Under **Import results** select an alias and choose **Review host**.
Use **Edit → New credential**, save the identity and then **Save host**.
**Run check** makes the first explicit test login.

The preview shows authentication warnings,
configured IdentityFile paths and the source config retained as an OpenSSH
fallback. Import does not create credentials or verify login; overwrite keeps
existing credential bindings and notes. The host editor supports ordered managed or
external ProxyJump aliases, reusable credentials, tags, notes and a manual
country/city override. Location does not run an automatic GeoIP lookup.

Select an alias to open its details. The view reads local workspace and route
metadata and never starts DNS, SSH, SFTP or vault access. It displays:

- Saved ordered route with external boundaries and a historical blocked-hop
  hint, rather than an untested live reachability verdict.
- Literal address scope, locally resolved IP snapshot, manual location,
  credential reference, jump usage and last successful check.
- Host-key state/fingerprint and sanitized system facts with observation time.
- Notes, saved directories, attached **Services** plugins, and assigned Agent Skills.

Opening host details never invokes a bound service plugin. Click **Manage** in
the **Services** card to attach or detach host service plugins (such as GPU,
Docker, systemd, Slurm, or Web UI tunnel hints), and click an explicit
operation button to run a check and view its typed output inline (with
cancellation support).

![Host details with cached connection and system metadata](https://xiayh0107.github.io/hoploom/assets/ui-host-details.png)

**Run check** verifies connectivity and saves resolved-IP/host-key observations;
it does not collect OS or hardware facts. **Collect host info** explicitly runs
the same read-only system probe as **Full diagnosis**, without its SFTP check.
The host-name preview automatically collects missing/stale facts after a
260ms hover; no extra button is needed. Missing fields show animated skeletons,
while saved values remain visible during refresh. Hover probes run one at a
time; successful snapshots stay fresh for 60 seconds and failures cool down
for 30 seconds. Failure keeps previous values and stops the animation.
Explicit collection remains in the System section of host details.
To backfill hosts after an upgrade, select the desired rows and choose
**Collect host info** in the selection toolbar. Batches accept 1-64 hosts with
concurrency 1-4 and a timeout of 1-120 seconds per probe (plus bounded SSH
transport grace); overlapping batches share the four-worker limit. Each host
gets its own result and one failure does not stop the others. No observation
is collected automatically on upgrade, page load, keyboard focus, opening
details, history navigation or while details are hidden. Only a deliberate
name hover or an explicit collection action initiates observation.
**Full diagnosis** remains available for profile/SSH/SFTP/system
troubleshooting.

Failed checks or system probes retain prior system facts. A successful SSH
handshake still updates connection health even if the subsequent system probe
fails. Changing hostname or port clears observations for the previous endpoint.
Saved facts and statuses
remain observations, not proof a host is currently online. The locally resolved
IP through a jump chain need not be the remote peer address; saved host-key
states never bypass OpenSSH verification.

**Browse files** opens the selected host's file workspace. **Copy** copies a
`hoploom connect ALIAS` command for the user's own terminal. Notes, saved-path
changes and Skill assignments are explicit local writes. Host Skill bindings
route instructions; they do not install or execute anything.

A folder paints as soon as its listing arrives. Where the host's shell and its
SFTP server see the same filesystem, that listing is a single remote round trip
that already includes owner names, exact UTC timestamps and symlink targets.
Otherwise the SFTP listing comes first and the precise metadata follows in a
second request, updating the rows in place, so the table is never held back by
it; a "Reading precise metadata…" chip marks that wait and disappears when it
ends or fails. Revisiting a folder in the same browser session paints the last listing
for that host and path immediately and revalidates behind it, so switching tabs
or stepping back through history does not show a loading screen again. The
cache is per host and holds only names, sizes and modes the server already sent;
it never mixes one host's files into another's view.

An unknown host-key error means the server's identity has not been trusted
locally; it does not establish whether the account password is correct.
Paste the copied `connect` command into your own terminal to review the
fingerprint under OpenSSH's normal `ask` policy. Compare it with a trusted
source before confirming. Saved passwords remain supplied by the vault.
Web checks do not accept keys, and changed or revoked keys require investigation.

## Files and saved directories

Returning to a previously opened file page through browser history requires
**Browse files** before a new SFTP read. A missing target asks for a new
selection. Canceling a download stops local delivery. If an upload reached
the host, check its destination and size before retrying. The transfer dock
tracks progress independently of the current page.

Above 200 hosts, the inventory renders the visible rows plus eight buffered
rows at each end. Keyboard navigation keeps its host identity and scrolls to
off-screen destinations; focused actions stay mounted during scrolling. Group
and route calculations use local indexes, and hidden fields never enter the
privacy-mode search index. Local metadata refresh retains the current snapshot
and merges duplicate reads; a check refreshes its affected hosts.

The directory cache holds at most 40 canonical folders and 20,000 returned
entries. Home aliases share a folder rather than duplicating its entries.
Uploads invalidate their actual destination even while the Files page is
closed. Endpoint, route, account and saved-credential revision changes invalidate
the affected host cache; ending the browser session clears it.

![Files workspace using disposable fixture data](https://xiayh0107.github.io/hoploom/assets/ui-files.png)

Files connects to the host you explicitly select and starts at its remote home
or the requested saved directory. Tabs keep independent host/path context.
Breadcrumbs and the editable location bar navigate directories; refresh is
explicit. Saved paths can be added, edited, removed and revisited without
retaining file contents. A saved path is a user bookmark, not proof that its
remote directory still exists.

The listing supports name filters, hidden-file controls, sorting and selection.
Filters reach the backend before its 5,000-entry response cap. Count hints show
returned entries, matching entries and total parsed entries, and report
truncation. Metadata includes type/size, permission bits, owner/group, nullable
numeric UID/GID, UTC modification time and symlink target. Missing enrichment
falls back to numeric ownership or an unavailable marker; the UI does not infer
a precise timestamp from the legacy SFTP date string.

Browsing returns metadata only. Previewing a file (**Preview** on a regular
file row), downloading a selected file, and **Upload here** are explicit
CSRF-protected actions, with the request bound to its original host and
directory. Clicking **Preview** opens the right-hand preview drawer and invokes
`POST /api/v1/hosts/{id}/files/preview` using the matching `file.previewer`
plugin (`official.preview-text`, `official.preview-media`, or installed heavy
previewers) with offset paging, cancellation, and no implicit reads on folder
load or row selection. Image previews render safely under CSP
`img-src 'self' data: blob:` without allowing external image URLs. The runtime advertises the 100 MiB web limit. Downloads
check source size before transfer and staged size afterward; nonregular entries
and symlinks with unverifiable target size are refused. Use `hoploom get` /
`hoploom put` for larger transfers.

**Previous file** and **Next file** use the visible, filtered and sorted regular
files in the current folder. Each click opens only the named file. A failed
read clears the old content. Use **Refresh preview** to retry. In an expanded
preview, Tab and Shift+Tab stay inside the panel. Escape clears a nonempty
row filter or source search first. With the search clear, Escape restores the
split view, then returns focus to the file on the next press.

For CSV and TSV, the built-in text preview offers **Table** and **Source** from
the same read. Sorting and filtering affect only the visible sample. Empty
numeric cells stay last in both directions. A successful refresh keeps the
filter and order for the same file and columns. Switching files or changing
columns resets them. The first row is treated as a header. Check **Sample**
and the byte range before interpreting counts. Invalid rows may leave only
the source. R, R Markdown and Quarto open as read-only source. See
[file formats](plugins.md#csv-tsv-and-analysis-scripts).

Transfers keep running when you switch file tabs, hosts or pages.
The **Transfers** dock lists each one until you clear it. Collapse the dock
to reach any file actions underneath it. Two run at a time and up to eight more wait; each
row can be cancelled. A row shows a percentage only for bytes actually counted:
first between the browser and Hoploom, then on the host while SFTP writes an
upload or fetches a download. Host-side upload progress is how far SFTP has
read the staged file, which Linux and macOS expose; on Windows the row says the
host is writing, without a percentage. Cancelling stops that SFTP transfer at
once, removes its partial copy and frees the server slot; a shared SSH
connection stays open. If the cancel reaches the host after an upload was
published, the row says the file may exist. A failed transfer is retried only when you
click **Retry**. Records exist only in memory: they never enter the URL, browser
history or storage, and they are cleared when the session ends. Reloading the
page while a transfer runs asks first.

An upload first refuses an existing destination. Its row in the dock shows
available existing metadata and offers a different filename or explicit
replacement. A new destination is staged beside its target and published with
SFTP's no-replace hard-link operation, protecting files created during transfer.
A server without this operation fails safely with an unsupported error.
Explicit replacement sends `overwrite=true`; the file is staged the same way and
swapped in with SFTP's atomic rename, so a cancelled or failed replacement leaves
the original intact. A symlink target, or a server without atomic rename, is
written in place. Cancellation stops it, but the target may already have changed;
the dock reports that uncertainty. Internal staging paths are never
returned. The server reads an upload only after the session, CSRF token and a
transfer slot are confirmed, stops at the size limit, and streams downloads in
chunks; its temporary files are removed however the request ends, including
when the browser disconnects. While another tab holds the server's slots, the
row says it is waiting; when the queue is full as well, the transfer fails with
a `busy` error that **Retry** can resubmit. The CLI's existing transfer
behavior is unchanged.

Permission denied, missing paths, authentication failure, timeout, conflicts,
size limits and unsupported publication have distinct errors. A failed or stale
listing is not presented as a newly empty directory or a successful connection.
Directory reads stop waiting in the browser after 45 seconds. **Cancel loading**
also ends the wait; **Retry** starts another read only when clicked. These
controls cancel the browser request and do not promise to immediately terminate
server-side SFTP work. Late results cannot replace another host, path or tab.
Uploads, overwrites and downloads are never automatically replayed.

## Tags

![Tags list and draft membership editor](https://xiayh0107.github.io/hoploom/assets/ui-tags.png)

Tags uses a searchable, sortable left list and a right-hand tag editor. Rename a
tag and check or uncheck host membership as one draft; All/Tagged/Untagged and a
host filter help choose members. Adding/Removing badges and the unsaved-change
count show what will change. **Save changes** writes the name and complete host
set in one transaction; **Discard** restores the saved state. Unrelated tags
remain attached to those hosts.

**New tag** can create an empty reusable tag or assign initial hosts. Deletion
requires confirmation, removes only that tag, and preserves host connection
settings. Names are unique without regard to case, limited to 40 characters,
and reject reserved commas/control characters.

## Skill Library

![Skill Library metadata and host assignments](https://xiayh0107.github.io/hoploom/assets/ui-skills.png)

The searchable left list shows registered name, path, status and assigned
hosts. The right view shows frontmatter description, local SKILL.md path,
readiness, last refreshed time and draft host assignments. **Save assignments**
replaces that Skill's complete host set; **Discard** restores saved bindings.
Save or discard a draft before refreshing metadata.

**Discover local skills** explicitly scans standard local skill roots and
reports available, registered, invalid or conflicting candidates. It does not
register anything. **Register skill** accepts an exact local path (a skill
directory or its SKILL.md); **Refresh** re-reads its metadata. Missing paths,
invalid frontmatter and name mismatches remain visible. A registered Skill must
have its host assignments removed and saved before **Unregister** can delete
its registration; the local file and directory are preserved.

One host can use several Skills and one Skill can cover several hosts. Bindings
make a Skill eligible for the selected hosts; normal trigger rules decide
whether an agent uses it. Discovery and registration install or execute nothing.

## Plugins

The **Plugins** navigation view (`#/plugins`) manages built-in, official
catalog, local, and draft plugins using the same two-column layout as Skills:

- **Installed list**: Filter by All, File previewers, Host services, or Drafts,
  and inspect tier (`declarative` vs `python_script`), origin, lifecycle,
  SHA-256 approval status, environment readiness, and bound hosts.
- **Detail actions**: Verify manifests, explicitly **Approve** Tier B content
  hashes, **Promote** drafts to active, enable/disable, install optional
  isolated Python dependencies (`deps-plan` / `deps-install`), attach/detach
  hosts, or remove non-builtin plugins.
- **Official catalog & discovery**: Install official Tier B heavy previewers
  (`official.preview-archive`, `official.preview-data`,
  `official.preview-document`) or scan `SSM_PLUGINS_DIR` locally without
  running any remote command. See [Plugins & Preview](plugins.md).

## Credentials

![Credentials inventory with metadata only](https://xiayh0107.github.io/hoploom/assets/ui-credentials.png)

Credentials has a searchable list with key/password/agent filters and a right
editor for the selected reusable identity. Ordinary list and detail reads show
metadata only and never read a key file or vault value. The vault name/status
may be unknown until an explicit operation observes the actual backend.

Password and passphrase replacements are entered directly into the local UI.
Leaving a field blank preserves the saved value; spaces remain part of the
secret. A saved passphrase is cleared only by the explicit clear control.
Replacing a password changes only the copy saved on this computer, and the
field says so. When a server's own password changes, `hoploom credential
rotate ALIAS` checks the new one against the server before saving it.
Private-key credentials point to a local file; the manager never deletes that
file when a credential is removed.

For a key, **Browse** opens a local path picker scoped to the directory you
explicitly authorize (default `~/.ssh`). This is a Web picker, not an OS-native
file dialog. It lists path/name/type only, skips links/junctions and rejects
navigation outside its scope. **Inspect** reads bounded key bytes locally to
show format, encryption, algorithm, SHA256 public fingerprint, bits and
permissions. Encryption can make algorithm/fingerprint unavailable until
**Validate** successfully verifies the supplied or existing saved passphrase.
Unsupported key formats return an explicit error. A permission assessment can
be unknown, especially when reliable platform evidence is unavailable.

The key is loaded in process memory; its bytes/passphrase are never returned or
placed in command arguments, environment variables or temporary files. The
save uses a short-lived, session-bound revision of the inspected file. Changing
the path, passphrase or clear selection invalidates the previous inspection;
if the file changes before commit, save fails and preserves the prior state.
Agent inspection is explicit and lists only local public agent identities.

**Test on host** authenticates the selected credential to any saved host,
including one not yet bound to that credential. It shows live stages and the
real method/outcome, runs no remote command, and preserves the host's binding
and health history. Password tests use only password authentication; key tests
use the selected private key; agent tests use only the agent without default
key fallback. The test uses the OpenSSH client Hoploom selected; on Windows
both the inbox `System32\OpenSSH` client and Git/MSYS OpenSSH are supported.
Normal host connections continue to use the managed OpenSSH
configuration. An unauthenticated `none` connection is reported as
`credential-not-used`. Test history belongs to the credential version; replacing
its material clears the current verified result while preserving older history.

**Delete…** loads a fresh reference preview. **Detach and delete** explicitly
removes exactly those host bindings and the credential in one transaction.
A stale preview conflicts before commit. If vault or managed-config cleanup
fails after commit, the UI shows a pending cleanup operation with **Retry
cleanup**; it does not pretend the secret was removed or restore the deleted
binding. The durable journal survives runtime restarts. The compatible default
DELETE/CLI removal still refuses referenced credentials. Hosts, files and
private-key files are preserved.

## Revealing a secret

1. Choose **Reveal** for a credential.
2. Authenticate with a registered passkey (Touch ID, Windows Hello or a
   security key), or an enrolled master password.
3. Consume a credential-specific, single-use grant valid for 30 seconds.

The master password is Argon2id-hashed and verification is rate-limited to five
attempts per minute. The revealed value is cleared after 15 seconds, on close,
or when the page becomes hidden. Reveal grants are revoked for all browser
sessions when the credential is deleted. Connecting, testing and key validation
consume secrets internally and do not require revealing them to the browser.

## Appearance and development

System, light, dark and high-contrast themes and seven accents are stored
locally. Teal is the default. All resources are bundled and the interface adapts
to compact and mobile widths.

See [the backend/API contract](backend.md) for route details and
[the frontend build guide](../frontend/README.md) for source, generated types,
reproducible assets and isolated verification. The [macOS desktop preview](../../desktop/README.md)
hosts this same UI in a private WebKit window. The regular browser launcher
continues to work independently.

## Redesign alignment (Paper "UI 重新设计", 2026-10)

The shipped React client now follows the Paper redesign's frame and page
structure. Shared pieces:

- **Page header**: optional uppercase eyebrow, 22px title (30px on Hosts and
  host details), 13px subtitle, hairline divider. Gutters differ by page family
  (Hosts/details 40px, other pages 32px) because the design file does.
- **Sidebar**: 232px, 34px navigation rows, RECENT entries with status dots,
  session footer with vault name. Files is not a navigation destination: open a
  host and choose **Browse files**, or use a `#/files/<id>` link.
- **Time and hints**: relative timestamps (`4 min ago`, `Yesterday 14:12`) via
  `relativeTime`/`relativeDate`, `KeyHint` chips for shortcuts, `StatusDot` for
  state that is also spelled out in text.

Per page: Hosts uses flex lanes (58px rows) with tag-scope chips carrying live
counts, pinned row actions with menu sections, and a details-hidden masking
mode. Host details is a 680px floating profile card over a dimmed canvas, with
a breadcrumb pager, route diagram, section cards, telemetry rows and a
connect-command bar. Files has a session tab strip,
three panel toggles (navigation rail, saved paths, tabs), a 240px saved-path
rail and humanised modification dates. Tags, Skills and Credentials use a 420px
list plus flexible detail pane.

The Hosts inventory follows Paper's flat white list, with parent/child route
order and connecting lines instead of route-group banners. Privacy mode keeps
endpoint and credential lanes in place with fixed masks, removes locations and
notes from rendered/searchable text, disables copying and uses the compact
teal privacy banner and eye toggle. Shift+H toggles it outside focused controls.
Hovering or focusing a host name opens a quick-preview card with the
same cached telemetry (status, last check, route, CPU load, memory/disk meters,
OS, arch, hostname and credential). Keyboard focus reads only saved values;
a deliberate hover refreshes missing/stale facts as described above. Opening a
host shows a floating profile card with separate identity, route, connection,
system, directory, notes and skills cards. System telemetry parses the cached
`free -h`/`df` observations into compact rows and segmented memory/disk meters
instead of a flat three-column grid.
Hide details suppresses these previews, including already-visible previews and
pending hover timers. Inventory keyboard navigation tracks host IDs rather
than row offsets across filtering or reordering, and never overrides focused
buttons/links, open dialogs or browser shortcuts. Saved diagnosis/edit row pins
remain functional across the redesign.

Ports follows the same table rhythm as Hosts for a different object: a saved
forward plus whether *this machine* is running it. The State cell is the point of
the page — `Running` carries the pid and uptime the server read from the process
table, `Saved` means the profile exists and nothing holds the port, and
`Orphaned` marks a process whose profile was deleted (the row still shows the
forward it holds, because the running record keeps that shape). Listing is
read-only on purpose: opening and closing stay in the terminal
(`hoploom tunnel open|close`), so a browser reload can never start a process,
and no button on this page mutates anything. The Listening column reports the
one thing worth warning about: `Loopback` for a `127.0.0.1` bind, `Exposed` when
a profile binds `0.0.0.0` (or another non-loopback address), and `on HOST` for a
remote forward. An orphaned record written before the bind was stored shows `—`
rather than implying either.

Audit renders the local append-only log newest first, with the event chips the
CLI's `--event` filter uses (exec/result, reveal, denied, tunnel, session, mcp).
Rows name what happened ("Ran a command", "Secret revealed", "Reveal refused")
and keep the technical half in monospace: the command line, or the tunnel and
forward. The page shows the credential *label* and slot for a reveal, never a
value — the API type has no value field at all — and a recorded command whose
credentials were masked is marked `MASKED`. Result, scoped host and time
range use server filters before the row limit. Search and group chips work
on the returned rows. Like Ports, the page is GET-only.

Credentials completes the Paper pass: the list filters with an All/Key/Password
segmented control, inline kind chips and per-credential host counts; the detail
shows cached key permissions (`● File found · 0600`), a 12-dot masked secret
with Reveal/Replace, an editable Type dropdown (the API keeps a credential's
kind immutable, so the control says so rather than silently changing it) and a
**Used by N hosts** history. Its dialogs use the Paper 560/440/520 panels: three
type cards for Add, typed-label confirmation for Delete, and a three-step
auth-only checklist with the `ssh-copy-id` remedy for Test. Credential tests
start only from **Run test**; opening or restoring a dialog never starts one.
Unbound credentials can be tested before any host binding changes. Probe
checkpoints turn green only after confirmed authentication; timeout, local
failure and other inconclusive outcomes show **Not confirmed** rather than
invented TCP/host-key success. Explicit authentication failures may belong to
a jump host, so routed tests do not attribute rejection to the target or offer
a target-key installation command without that evidence.

Skills shows `Registered` in the list while the detail keeps `● Readable`, and
Discover is the inline 72px control. Tags creation deliberately stays a modal
(a deviation from the Paper inline artboard) because the existing modal already
carries the create contract and focus trap.

Capabilities kept deliberately: theme and accent pickers stay in the sidebar
footer, Files keeps an edit-path control (screen-reader reachable, not drawn),
per-row download stays mounted and reveals on hover/selection, "Import SSH
config" keeps its portable label, reveal protection stays reachable from the
Credentials header lock, and local key browse/validation remains behind
explicit controls.
