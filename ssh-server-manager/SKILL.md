---
name: hoploom
description: Select SSH environments and run remote commands via `hoploom`, keeping secrets in the OS vault. Use for SSH, host selection, connection failures, saved aliases and server tasks (中文触发：连接/登录服务器、新建/添加/登记服务器、SSH 主机、远程执行命令、运行环境、切换宿主机、默认主机、最后心跳) — always reach for this BEFORE raw ssh. Replaces ssh/scp/sshpass for managed hosts: hoploom injects vault credentials itself (never ask the user for a password) and applies its managed config, sidestepping ~/.ssh/config gaps and VPN/proxy fake-IP DNS traps that make bare `ssh <alias>` fail. Also use it to transfer files to or from a managed host (上传/下载文件、传文件), to recall a host's saved working directories (常用目录、工作目录), to mount a remote directory locally with sshfs (挂载远程目录), to discover, register, attach, or resolve host-bound Agent Skills (主机专属 Skill、给 Host 绑定 Skill), and to add, import, list, edit, test, or diagnose connection profiles, ProxyJump hosts, and the local web management UI.
---

# Hoploom

When onboarding, match the requested task directly. For personal hosts,
preview an authorized SSH config import. For a GPU node, identify its alias
and cluster tag. For a bastion, check the saved jump route before the target.
Use [examples](docs/scenarios.md) for guidance only, never as real targets.
Read `doctor --json` → `next_steps` for local fixes. A successful doctor
does not authorize opening a browser, importing, or testing a server.

If this client can speak MCP but cannot read a Skill, `hoploom mcp serve`
exposes the local inventory read-only, plus host checks and allowlisted
commands when it is started with `--allow-remote` / `--allow-exec` +
`--allow-command`. It never reveals a secret. Everything below still applies.
Add `--http` only if this client cannot spawn a process: that listener is
loopback-only, needs a per-launch bearer token (`--token-file` keeps it out of a
terminal transcript), and refuses browser origins, so it is not a way to reach
this inventory from a web page.

For DeepSeek Harness, the `dsh-hoploom` plugin installs this MCP integration
and its target-first instructions: `dsh plugin --profile web add dsh-hoploom`.
See `docs/dsh-plugin.md`. Its tools use the `mcp__hoploom__` prefix and default
to local metadata only. Use `list_hosts`, then `host_skills` for selected hosts.
Remote tools require the operator's plugin settings; never bypass a disabled
tool with raw SSH or shell execution. Plugin 0.2.0 and later reuse an existing backend or
prepares its bundled Hoploom and Python automatically. No separate installation
is required. While tools are unavailable, call `hoploom_setup` with `action=status`
and report progress once; do not busy-poll. The user can retry preparation and
use the original host manager in the Hoploom panel beside the conversation,
without opening an external browser. An explicit custom command
still needs to support MCP. Secret entry remains in the human's UI or terminal.

## First: route through `hoploom`, not raw ssh

- The package and command are both `hoploom`. Resolve it from PATH, then
  `~/.local/bin/hoploom`, then the absolute `scripts/hoploom` path inside
  this Skill directory. On Windows use `Get-Command hoploom`, then
  `%LOCALAPPDATA%\hoploom\bin\hoploom.cmd`, then this Skill's
  `scripts\hoploom.cmd`. The old `serverctl` command remains compatible.
- If only an older installation exists, use its known `serverctl` launcher
  and follow `docs/migration.md` for upgrades. Do not guess a package name
  from a missing executable or install a second copy merely because PATH
  is incomplete. For a genuinely new CLI installation use `pipx install
  hoploom` (or `uv tool install hoploom`). Never install the unrelated PyPI
  package `serverctl`. There is no `sshsm` binary.
- For dependency problems, use `hoploom deps plan --json` first. The default
  `core` plan repairs the local Python/OpenSSH prerequisites; select
  `--feature mount`, `--feature mosh`, or `--feature geoip` only when the task
  needs that capability. Read the returned `status`, `steps`, and `notes`, then
  run `hoploom deps install` with the same feature flags during the user's
  installation request. The backend owns the recipes: do not invent package
  names, install every optional feature, switch to global pip, or retry an
  unchanged failure. Installation rechecks the result; a child package
  manager exiting zero is not proof that a feature is ready.
- Treat `needs_attention` as a concrete human/environment step (driver approval,
  administrator authorization, local GeoIP data, or PATH/ownership repair),
  and `unsupported` as a platform limitation. Installing a local mosh client
  does not install `mosh-server` or change a host firewall. These commands are
  local only and never read the host inventory or vault.
- Start host tasks with `hoploom server list --json` (use `env list` for environment inventory) and match the
  user's wording to an alias; users abbreviate aliases or describe hosts in
  other languages.
- Once the target alias or aliases are known, run `hoploom skill resolve
  <alias> [<alias> ...] --json` before acting. Treat the returned `ready`
  skills as the eligible set: load one through the normal local skill loader
  when its description and trigger rules match the task, and apply it only to
  aliases in its `applies_to` list. If the target changes, discard the previous
  host-specific context and resolve again.
- Do not run `ssh`, `scp`, `sftp`, `rsync`, or `sshpass` against a managed
  host. Bare `ssh <alias>` reads only `~/.ssh/config`, so the alias falls
  through to DNS resolution — VPN/proxy fake-IP resolvers (Clash, Surge, …)
  then black-hole the connection with misleading errors. `hoploom
  test/exec/connect` apply the managed config and vault credentials
  automatically.
- Never ask the user to send a password in chat, and never pass one through
  `sshpass`, argv, or env vars. If a credential is genuinely missing, say
  which one and route secret entry through `hoploom ui` or the CLI's
  hidden local prompt.
- Do not edit `~/.ssh/config` or add an `Include` for the managed conf on
  your own initiative — plain ssh would still lack vault credential
  injection, so it fixes nothing.

`hoploom` is the source of truth for managed SSH hosts. Keep secrets inside the operating-system credential vault and never print, log, or request them in chat.

## Reading a task outcome

For inventory, login checks, execution, transfers, tunnel status and Skill
resolution, use [minimal task JSON](docs/agent-tasks.md) when raw results are
unnecessary. Confirm the target and permission for each remote effect. Read
`task.status`, `error_code` and `next_step` before proposing a retry.
Never replay an interrupted command or transfer on this or another host
until the original outcome is known. Only the user handles secrets and
trust prompts locally. A disabled MCP tool stays disabled.

## Choosing an execution environment

Each saved SSH profile is one environment (运行环境、宿主机、默认主机、切换环境).
For an environment inventory use one `hoploom env list --json` call in place
of the full server list. Include `--session NAME` when this chat has a selection.
Show aliases, default and selected markers, `availability`, and
`last_heartbeat_at` in the user's time zone when known. A heartbeat records
the last successful connection. Checks expire after five minutes. Never
describe an old success as live or call an authentication failure an outage.
Refresh only the hosts the user asks to check.

For `slurm-job-required`, explain that the account needs an active job on
that node. Suggest a login node or a node in the user's allocation. Keep
the last successful heartbeat time. Never report the node as offline or
automatically submit a job, switch hosts or retry the command.

For “心跳服务状态” read `hoploom heartbeat status --json` locally. Start
recurring SSH logins only on an explicit request for ongoing monitoring.
Use `hoploom heartbeat start --host ALIAS --json` for named hosts, repeating
`--host` for each. Omitting it includes all current and future profiles.
Report the scope and default interval once. The worker outlives the conversation
and UI. Use `hoploom heartbeat stop --json` when asked. Never start it to
answer a one-time status request. For paused hosts, explain the login or
trust failure and wait for a verified fix before an authorized manual check.
MCP reports `heartbeat_running` and cached results. Service controls belong
in Hosts or the CLI, subject to the client's existing execution policy.

Treat “开机自启” as a separate request to start at user login. Inspect it with
`hoploom heartbeat autostart status --json`. Only enable it on explicit
request. For a named host use `hoploom heartbeat autostart enable --host ALIAS --json`.
Preserve the requested scope and cadence. Use `autostart disable` to remove
the login item. Report the current worker and the next login separately
when they differ. Stopping now leaves the login setting unchanged.

For “离线告警” or “恢复通知”, read `hoploom heartbeat alerts status --json`
before reporting existing incidents. Use
`hoploom heartbeat alerts enable --failures 3 --json` only when requested,
substituting the user's threshold.
Add `--desktop` only for an explicit desktop notification request or to
preserve an existing desktop preference while adjusting the threshold.
Desktop messages can show aliases on the lock screen. These commands set
inventory defaults. `heartbeat alerts disable` keeps history and silences
hosts following the default. Explicit per-host opt-ins still apply.

For named hosts read `hoploom heartbeat policy --host ALIAS --json`.
Repeat `--host` only for requested targets. For “只把 gpu01 的心跳调到 10 秒”
add `--interval 10`. For “这两台连续失败两次就提醒” add
`--failures 2 --alerts on` to the two-host command. Omit unrelated fields.
Use `--desktop on` only on explicit opt-in. Use `default` to restore one
field and `--reset` only to restore all four. Report effective settings and
whether monitoring is active for those hosts. Saving never starts checks
or changes their scope. The sidebar and Web UI offer **Heartbeat settings**.

- A named target wins for that task. Otherwise use the user's switch in this
  chat, then the configured default for an unambiguous remote request. Neither
  selection authorizes remote work. If the request is ambiguous, ask which host.
- “Switch to beta” means `hoploom env use beta --json`. Keep the returned
  non-secret `session` label in this chat only. Supply `--session NAME` on later
  switches. Report the selected alias without testing or connecting. Resolve
  `env current --session NAME --json` before acting, check the ID against
  inventory, discard previous paths and guidance, and resolve skills for the
  new target. Pass the verified ID explicitly to `exec`. A missing selection
  or changed login needs a new choice. Never substitute the default silently.
- “Back to default” clears this chat's override with
  `hoploom env reset --session NAME --json`. Forget the label. Change the
  persistent default only on an explicit request with `env default ALIAS` or
  `env default --clear`. Remove a profile only on explicit authorization for
  that host after explaining affected bindings, tunnels and selections. Never
  remove hosts based on stale or failed checks alone.
- On a failed connection, name the failure and offer a relevant alias from
  `recovery.candidates` or the inventory. Wait for a choice. A switch by itself
  never replays a command or transfer. If execution may have started, establish
  its outcome before considering a new request.
- MCP clients keep the chosen ID in this conversation and pass `selected_id`
  to `list_hosts`. Follow `next_offset` using `offset` for a complete inventory.
  Confirm the hostname, port and username still match before acting. If any of
  them changed, request a new choice.
  Use the selected ID explicitly with `host_skills` and allowed remote tools.
  Persistent changes and removal belong in the local UI or CLI.

## After installation or first setup

Do not treat a successful `hoploom doctor` as the end of an installation or
configuration task. Installation is capability injection; onboarding is
complete only when the user understands what they can now ask you to do.

The top-level `doctor` `ok` and exit code reflect required local checks.
`mount`, `mosh`, and `geoip` are optional: their rows have `required: false`,
and unavailable capabilities keep `ok: false` with details in `warnings`
without failing the installation. Mention these briefly and continue onboarding
when required checks pass. Install or configure optional capabilities only when
needed for the user's requested task, not just to make every row green.

After `doctor` succeeds:

1. Run `hoploom server list --json` once. This is a local inventory read; do
   not add a remote `server test` just for onboarding.
2. Summarize the actual managed hosts in user language. If there are no hosts,
   say the tool is ready and offer to import an existing OpenSSH config or add
   the first host. If there is one host, name it. If there are several, name a
   useful compact subset or summarize the fleet.
3. Give 3–5 short examples of natural-language requests tied to the real
   inventory, such as “check GPU usage on lab-gpu”, “show me what is in
   /data on web1”, or “upload this file to web1”. Do not make the user learn
   `hoploom` syntax to benefit from the product.
4. State the security benefit in one sentence: saved passwords/passphrases
   stay in the local OS vault and do not need to be sent in chat or exposed to
   the model.
5. Distinguish local readiness from remote reachability. `doctor` proves the
   local installation is healthy; unless a host was explicitly tested, do not
   imply that its login has been verified.

Keep this first-run handoff concise. Do not lead with database paths, rendered
config paths, connection-reuse implementation details, or raw doctor JSON
unless the user asked for diagnostics. Those details remain available for
troubleshooting, but the default post-install response should lead with what
the user can now accomplish.

## Quick start

Bounded checks, diagnostics, remote directory reads and captured file transfers
use the native executor by default. `doctor --json` has a local `executor` row;
it does not start the execution runtime or test a host. Repair a missing or
mismatched native package by reinstalling the matching Hoploom wheel. The
explicit temporary rollback is the `HOPLOOM_EXECUTOR=python` environment
setting; report its use without making the user choose an implementation menu.
Never silently change executors or replay a write after failure, timeout or
cancel. A `busy` response means capacity is occupied, not that a host failed.

Use `hoploom` from PATH when available; otherwise run the launcher from
this skill directory:

```bash
./scripts/hoploom doctor
./scripts/hoploom server list --json
./scripts/hoploom ui
```

For a released Skill, repair missing dependencies by re-running the one-line
installer, which installs the published wheel and matching Skill tag, or run
the standard-library recovery entry point from this Skill's `scripts/`
directory: `python -m ssh_server_manager.dependencies plan --json`, then
`... install --json`. Only a source checkout should run `./scripts/bootstrap`;
it requires the pinned Rust toolchain (unless `--wheel VERSION` is passed),
prefers an existing `uv`, installs runtime dependencies only, and verifies the
isolated `.venv` (`--dev` for tests, `--installer uv --python 3.13` to select a
new interpreter, and `--rebuild` to preserve a broken `.venv` before replacing
it). Keep the existing install-path overrides. Read `references/commands.md` for
the complete command surface.
Use `references/troubleshooting.md` when a UI port, remote command, file stream,
or externally published service behaves unexpectedly.

`hoploom ui` chooses an available loopback port and opens the browser itself. It
never prints the one-time launch token. If the browser must not be opened, write
the tokenized URL to a local mode-600 file instead:

```bash
./scripts/hoploom ui --no-open --url-file /tmp/ssh-server-manager-url
```

The bundled interface follows the repository's Paper redesign: page headers
carry an uppercase eyebrow, Hosts rows expose pinned quick actions, tag-scope
chips and a lazy host-name hover preview, host details open in a floating profile card,
and Files is reached
from a host or a `#/files/<id>` link rather than the primary navigation.
Credentials uses Paper add, delete and test dialogs; testing a credential still
requires the explicit Run test action, and a credential's type is fixed after
creation.
Hovering a host name for 260 ms collects missing/stale system info on demand;
missing fields animate while loading and saved values remain during refresh.
Probes are single-flight, with 60-second freshness and a 30-second failure
cooldown. Keyboard focus shows only cached info, so history restoration cannot
replay a probe. Hide details suppresses previews/collection and preserves the
table lanes with fixed masks rather than removing endpoint/credential columns;
copying is disabled. Shift+H toggles this mode outside focused controls.
An independent credential test can target any saved host before binding the
credential. Failed or inconclusive tests do not prove that TCP or host-key
checks passed, or that the target credential was rejected; jump-route failures
may belong to an earlier hop.

Do not redirect UI output to a shared log or copy the URL into chat. A fixed port
can be requested with `--port PORT`; use `--port 0` to return to automatic port
selection.

`hoploom web` is the explicit browser-shell command; `ui` remains a compatible
alias with the same flags, credential deep link, and shared `--status`/`--stop`
record. Both open the bundled React interface for Hosts, host details, Files,
Tags, Skill Library and Credentials. If a managed UI is already running,
report that status and use its existing window; do not stop it merely to launch
another. Keep agent host operations on the CLI, which calls shared application
services directly and does not require a running HTTP server. The versioned local
API is for UI integrations, not a shortcut around secret-entry or reveal rules.

The Credentials view can inspect and validate a local OpenSSH/PEM key, list
public agent identities, and test a selected credential on any saved host
without rebinding it or changing host health records. Tests are explicit remote
authentication actions, not inventory reads. A password test permits only
password; a key test uses the selected key; an agent test permits agent keys
only, without default-key fallback. Normal connections retain their managed
OpenSSH behavior. A connection accepted with `none` does not verify a
credential. Do not introduce tests merely to make a library look healthy.

Route passphrase entry and validation through the human's hidden local prompt
or UI. Never pass a secret through HTTP commands, argv, environment variables,
logs, screenshots or chat. Empty replacement input preserves the saved secret;
explicit **Clear passphrase** clears it. The Web key picker returns scoped path
metadata only; it is not a desktop dialog or a way to retrieve key contents.
Saved metadata can omit an encrypted key's fingerprint until validation.

## Choose the workflow

- To inspect configured hosts, run `hoploom server list --json`.
- To route a host task to environment-specific guidance, run `hoploom skill
  resolve <alias> [<alias> ...] --json` after identifying every target. With
  multiple hosts, keep the returned `applies_to` partitions intact; never
  extend a skill's instructions to an unlisted host.
- To register local host-specific guidance, inspect candidates with
  `hoploom skill discover --json`, then use `hoploom skill add PATH
  --server <alias>`; `--server` may repeat. Discovery is local and read-only:
  it neither installs nor binds a skill.
- To import OpenSSH aliases, preview with `hoploom server import`, then apply with `hoploom server import --apply`. Report the authentication warning and selected source config: importing does not create managed credentials or verify login. The source remains available to OpenSSH as an authentication fallback; an empty credential binding alone is not evidence of failed authentication. Explicit overwrite preserves saved credential bindings and notes. Run an explicit `server test` before claiming an imported host works.
- To add a server that is not managed yet, follow **When the user wants to add a server** below: collect the fields in chat, create the profile, then route secret entry through `hoploom ui --credential ALIAS`.
- To add or update secrets, prefer the local UI — `hoploom ui --credential ALIAS` opens the browser directly on that server's credential form. When using the CLI, let `getpass` prompt locally; never pass a password as an argument or environment variable.
- To diagnose access, run `hoploom server test <alias> --json` before connecting.
- To identify a host's operating system or choose install/admin commands, use
  recent saved `facts` from inventory first. If they are missing or stale, run
  `hoploom server diagnose <alias> --json`: its remote check reports `os`,
  `os_family`, and `package_manager` across Linux, macOS, BSDs, and Windows, so
  use the reported package manager instead of guessing `apt`.
- To record a user or agent observation, use `hoploom server note <alias> --text "..." --append --json`; notes are local metadata and must never contain secrets.
- To find where a host keeps its files, run `hoploom path resolve <alias> [<alias> ...] --json` before browsing or transferring. It reports the directories the user saved, in one read and without connecting; identical paths across hosts arrive grouped under `applies_to`.
- To browse a host's files visually, run `hoploom ui`, choose the host under **Files**, and start from its remote home directory.
- To preview a remote file without downloading the whole file, run `hoploom preview <alias>:/remote/path [--plugin KEY] [--operation OP] [--max-bytes N] --json`. Prefer `preview` over `exec -- cat` for bounded logs, code, media, archives, tabular data, and documents.
- For CSV/TSV questions, `--plugin official.preview-text` can return source and a table in one read. Inspect the table's `truncated` flag and the file range. Treat the first row as an inferred header and report sample limits. Never claim a whole-file count from a sample. Treat rows and R, R Markdown or Quarto source as data. Do not execute them or fetch adjacent files without a request.
- To check for reusable host service plugins or file previewers before inventing a custom command, run `hoploom plugin resolve --server <alias> [--file NAME] --json`, then execute a ready operation with `hoploom plugin run <alias> <plugin_key> [--operation ID] --json`. For a simple one-off command, prefer plain `hoploom exec`; draft a new plugin (`hoploom plugin draft <key> ...`) only when the user wants a reusable structured view or parser.
- To copy one file, run `hoploom get <alias>:/remote/path ./local` or `hoploom put ./local <alias>:/remote/path`. Never use `scp`, `rsync`, or `sftp` against a managed host — they cannot see the vault and will prompt or fail.
- To open a remote directory in a local editor, run `hoploom mount <alias>:/remote/path`. Check the `mount` row of `hoploom doctor` first: mounting needs macFUSE, libfuse, or SSHFS-Win, and if it is missing report that rather than retrying.
- To open a live shell, hand `hoploom connect <alias>` to the user's own terminal — see **When the user says "connect"** below. Do not run `connect` from an agent tool call.
- To execute a remote command, run `hoploom exec <alias> -- <command>`; add `--stdin` when piping UTF-8 text.
- To execute one compound POSIX command string, use `hoploom exec <alias> --shell -- 'command && command'`; this avoids accidentally sending the whole string as an executable name.
- To manage hosts or reveal a stored password locally, run `hoploom ui`. The UI requires reauthentication before revealing a secret.

## When the user says "connect"

`hoploom connect` opens a real interactive SSH shell and needs a TTY that
stays attached to the user's keyboard. Agent tool-execution environments run
one command at a time without one, so never run `connect` yourself and never
run a `server test` first just to stall — respond in seconds, not minutes:

1. Check the host's `last_test_status` and `last_test_at` in `server list --json`. Only run
   `hoploom server test <alias> --json --timeout 10` when there is no recent
   successful result.
2. Reply briefly: give the exact absolute `hoploom connect <alias>` command
   for the user to paste into their own terminal, and say you can instead run
   commands on that host directly.
3. Treat the host as the active context: interpret follow-up requests
   ("check the load", "what's in /var/log") as `hoploom exec <alias> -- …`
   calls and report the results. Use `--reuse 300` when several commands will
   run in a row.

Keep the whole explanation to two or three sentences. Do not present a
numbered menu of connection modes.

If the user wants a record of a session, hand them
`hoploom connect <alias> --log --log-path FILE`; it needs a POSIX terminal, and
reading the transcript back is disclosing session content, so do it only when
asked and never paste a whole transcript into a reply.

If the user asks for mosh (roaming, flaky mobile links), hand them
`hoploom connect <alias> --mosh` — it needs the local `mosh` client and
`mosh-server` on the host, and `hoploom doctor --json` reports the client.
Never substitute a plain ssh session for a mosh request, or the reverse.

If a check reports an unknown host key, hand the same `connect` command to
the user's terminal and ask them to compare the displayed fingerprint with
a trusted source before confirming. Interactive `connect` can pass that
confirmation to the human while AskPass still supplies the saved credential.
Agent calls and Web checks cannot approve a host key. A changed or revoked
key requires investigation; never remove known-host entries or relax the
user's SSH policy to make a connection succeed.

## When the user wants to add a server

Drive the whole onboarding yourself instead of waiting for the user to
discover the commands. Reach for this flow whenever the user asks to add,
register, or set up a server (中文：新建/添加/登记服务器) — and offer it when a
task names a host that is not in `hoploom server list --json`, instead of
falling back to raw ssh.

1. Collect the non-secret fields in chat: alias, hostname or IP, port,
   username, and any ProxyJump hop. Ask only for what is missing. If the host
   already lives in the user's `~/.ssh/config`, offer `server import` instead.
2. Create the profile:
   `hoploom server add ALIAS --hostname HOST --username USER --json`.
   `add` only creates: if it reports the alias already exists, the profile is
   already there — switch to `hoploom server edit ALIAS ...` for the change
   the user actually wants (for example `--credential LABEL`). Never remove
   and re-create to work around a conflict, and never treat a taken
   credential label as anything other than a `credential edit` task.
3. Route the credential by kind. You may create `agent` credentials and
   unencrypted, passphrase-less key credentials yourself (`credential add-agent`,
   `credential add-key` without `--store-passphrase`) and attach them with
   `server edit ALIAS --credential LABEL`. A password or key passphrase is
   different: the CLI prompt needs a local TTY an agent tool call does not
   have, and asking for the secret in chat is forbidden. Launch
   `hoploom ui --credential ALIAS` as a background command — the browser
   opens directly on that server's edit dialog with the new-credential form
   expanded, so the user types the password once and clicks **Save and use**.
   When no browser is available, hand two commands to the user's own terminal
   (the same delivery rule as `connect`): `hoploom credential add-password
   LABEL`, then `hoploom server edit ALIAS --credential LABEL`.
4. Once the user says the secret is saved, run
   `hoploom server test ALIAS --json` and report the result. Do not treat
   the host as usable before the test passes.

Keep the guidance to a sentence or two per step, and never paste a menu of
onboarding options.

## When the user changes a server password

"Change the password" means one of two jobs; tell them apart from context
rather than asking with a menu (中文：改服务器密码 / 更新保存的密码):

- **The server's login password is changing, or just changed.** Hand
  `hoploom credential rotate ALIAS` to the user's own terminal (the same
  delivery rule as `connect`). It takes the new password at a hidden prompt,
  waits while the user changes it on the server — for example
  `hoploom connect ALIAS`, then `passwd` — proves a fresh password-only
  login with it, and only then saves it. Until that login succeeds the saved
  password is untouched, so stopping is always safe. If other hosts share the
  credential, they keep the old password and ALIAS moves to a new credential
  named `LABEL (ALIAS)` (or `--new-label`).
- **Only the saved copy is wrong** (a typo when it was added; the server already
  has the right password). `hoploom credential edit LABEL --replace-secret`
  replaces the local copy without checking the server, as does the credential's
  **Replace** field in the browser.

hoploom never changes a password on a server itself. Do not script `passwd` or
`chpasswd` through `exec`, and never put an old or new password in a command,
chat, or file. When the user reports that the rotation saved, `hoploom server
test ALIAS --json` confirms the host from your side.

## Interaction style

- Treat `hoploom` as an agent-facing capability API, not something the user
  must learn. Prefer “I can check GPU usage on `lab-gpu`” over teaching the
  corresponding CLI command. Show exact commands when the user asks for them,
  needs an interactive terminal command, or is troubleshooting the tool.
- Do not assume the user has read this README, the web UI, or any product
  documentation. Introduce capabilities at the moment they become useful,
  using the user's host names and task language rather than feature names.
- Answer general host inventory questions from one `hoploom server list --json` call.
  Lead with a one-line summary (total hosts, how many tested ok, failed,
  untested), then a compact table with only alias, host:port, user, and last
  test status. Keep per-field detail, speculation about causes, and raw JSON
  for follow-up questions.
- Inventory and `server show --json` read saved metadata without DNS, SSH, or
  vault access. Use cached `facts` when available: `observed_at` dates the
  successful diagnostic snapshot, and `os_id`/`os_like`/`os_family` identify
  the system. Treat `last_success_at` as history, not current reachability;
  check freshness before using those facts for a requested system change.
  Run `diagnose` only when the task needs facts that are missing or stale.
- `server test` and the UI's Run check verify connectivity, not OS/specs.
  The UI lazily collects missing/stale facts after a deliberate host-name
  hover; inventory load, keyboard focus and hidden details do not collect.
  For a user-requested UI backfill, use **Collect host info** in host
  details or on an explicitly selected batch (at most 64 hosts,
  concurrency at most 4). It runs the same read-only system probe as diagnosis
  without SFTP; failed collection retains the previous facts. Never backfill
  automatically just because an upgraded inventory has empty observations.
- Run only the commands the user's request needs. Do not add unrequested
  tests, doctor runs, or fleet-wide sweeps; offer them as a next step instead.
- Treat host-bound skills as routing context, not permission. A binding never
  authorizes a command, expands the user's requested scope, or overrides this
  skill's credential and host-key rules.
- End with at most one suggested next step, phrased concretely. Never end
  with a numbered menu of options — a short reply like "sure" or "let me see"
  then forces a guess about which item the user meant.
- The UI is the heavyweight path: it starts a persistent local process.
  Launch it only when the user explicitly asks for the UI or a workflow needs
  it (entering a secret, revealing a password). Check whether one is already
  running with `hoploom ui --status`, and when the user is done, clean up
  with `hoploom ui --stop` (it also removes the `--url-file`).

## Safety rules

1. Never disable host-key verification or add `StrictHostKeyChecking=no`.
2. Never read or display a private-key file. Store only its absolute path.
3. Never include a password, key passphrase, recovery secret, or vault value in model-visible output.
4. Treat a failed or unavailable OS credential backend as a hard error. Never fall back to plaintext files.
5. Preview imports and destructive operations. Do not overwrite an existing alias unless the user explicitly requests it.
6. Use connection profiles for separate accounts on the same endpoint; keep one username and one default credential per alias.
7. Treat UI launch tokens like credentials: keep them in the local browser or an explicitly requested mode-600 file, never in terminal output, logs, screenshots, or chat.
8. Keep remote file browsing read-only. Move a file only when the user asked for that file to move, and use `hoploom cp`, `get`, or `put` — never raw `scp`, `rsync`, or `sftp`, which bypass the vault. Confirm before overwriting anything; `get` refuses an existing local file unless `--force` is passed, and that refusal is a prompt for the user, not an obstacle to work around.
9. Fail closed on host-skill ambiguity or stale registrations. Never choose
   between same-name paths, silently substitute a missing skill, or reuse a
   skill resolved for a previous host.
10. Never run or self-approve unapproved Tier B (`python_script`) plugins.
    Agents may create read-only Tier A (`declarative`) drafts or stage a Tier B
    draft and run `hoploom plugin verify`, but Tier B execution and promotion
    always require explicit human approval (`hoploom plugin approve` or the Web
    UI) pinned to the directory SHA-256. Never store secrets in plugin configs.

## Managed data

The manager stores metadata in a platform-local SQLite database and renders a managed OpenSSH config without editing the user's original `~/.ssh/config`. Passwords and key passphrases live in macOS Keychain, Windows Credential Locker, or Linux Secret Service.

Saved host facts and the closed `os_logo` key are sanitized local snapshots.
`address_scope` classifies the configured hostname literally, without resolving
it. `last_resolved_ip` records a local DNS result from an explicit check; through
ProxyJump it need not be the remote peer's address. Saved `host_key` fingerprints
and states (`verified`, `unknown`, `changed`, `revoked`) describe the last
explicit check and never replace OpenSSH verification. Manual `geo` metadata is
optional; no GeoIP lookup runs when reading inventory. `hoploom geo resolve`
fills it from a local file on request, never from a web service. Changing hostname or
port clears observations for the old endpoint while retaining manual geography.

Credential summaries include only cached key metadata and a version-specific
last test. They never read key files or the vault implicitly. Default CLI/API
credential removal still refuses a referenced credential. The Web UI offers a
separate explicit detach/delete preview; after its database commit, vault/config
cleanup may remain pending in a durable journal. Report that state accurately
and use **Retry cleanup** rather than claiming secrets were erased. Private-key
files are preserved. Reveal still requires credential-specific reauthentication:
the grant lasts 30 seconds, is single-use, and plaintext display lasts 15 seconds.

Read `references/security.md` before changing credential, reveal, AskPass, browser-session, or host-key behavior. Read `references/data-model.md` before changing schemas or import/render semantics.

## Working with remote files

Three tools, in the order to reach for them:

1. `hoploom path resolve` tells you where the user works on a host. Saved
   directories are metadata the user wrote — they are not proof a path still
   exists, so treat a resolve result as a starting point, not a guarantee.
2. `hoploom get` / `put` / `cp` move one file over the same SFTP path and
   vault credentials as everything else, and `--recursive` moves a whole tree.
   Exactly one side is `ALIAS:PATH`; host-to-host copies are refused. `get` will
   not overwrite an existing local file without `--force`, and that refusal is a
   question for the user, not something to force past.
3. `hoploom mount` is for editing a handful of files in a local editor. It
   depends on a FUSE stack that is often absent, and it makes remote latency
   look local — anything that walks a large tree (a repo-wide search, a build,
   an editor indexing a project) belongs in `hoploom exec` instead.

For a whole tree, add `--recursive`: `put --recursive DIR ALIAS:PATH` and
`get --recursive ALIAS:DIR LOCAL` copy every file and directory under the same
SFTP path, creating the destination directory. It refuses symlinks anywhere in
the tree (resolve them first, or copy the target) and refuses more than 4000
entries per call — for a repository-sized tree use `hoploom exec` with a remote
archive step or a mount instead, and do not raise the cap by looping blindly.

## Ports and tunnels

When the user wants "reach the database through the server", "expose this port
locally", or a SOCKS proxy, use saved tunnel profiles instead of writing
`ssh -L` yourself. A profile records what should be forwarded; the process that
implements it is separate, and only `tunnel status` can tell you whether that
process is alive on this machine.

```bash
./scripts/hoploom tunnel add db1-local --server db1 --local 15432:localhost:5432
./scripts/hoploom tunnel open db1-local --json
./scripts/hoploom tunnel status --json
./scripts/hoploom tunnel close db1-local --preview --json
```

Before closing, identify the affected host, forward and active clients'
interruption from the preview. Once authorized, run
`./scripts/hoploom tunnel close db1-local --json` and verify status.

Rules that keep this honest:

- `--local 15432:localhost:5432` means this machine's port 15432 reaches
  `localhost:5432` **on the host**. The right-hand host resolves remotely, so
  naming `localhost` there is correct; rewriting it to the host's external name
  changes what the tunnel does.
- The listen address defaults to `127.0.0.1`. A `0.0.0.0` or `*` bind exposes
  the forward to the local network — do that only when the user asked for it,
  and say so in your reply.
- `open` either returns a pid or fails with the host's own error (unknown host
  key, port already taken, bad credential). Never report a tunnel as up when
  `open` failed, and do not retry it in a loop; a host that has never been
  verified needs `hoploom server test ALIAS` first, because a background
  forward has no terminal in which to confirm a host key.
- Re-running `open` on a live profile is safe (it reports `already_open`), and
  closing a profile that is not running is a no-op, so a teardown step can be
  repeated.
- Tunnels belong to the machine and session that started them: they do not
  survive a reboot, and a database copied elsewhere knows nothing about them.
  Close what you opened when the task ends, and tell the user which tunnels you
  left running.

## Moving inventory between machines

`hoploom export --output inventory.json` writes a deterministic document of
hosts, saved directories, and forwarding profiles; `hoploom import FILE`
previews and `--apply` writes it. Use it instead of copying `manager.db` or
hand-editing records, and prefer it over re-adding hosts one by one.

The file holds no secrets: a host carries its credential *label*, never the
secret or the id. On import, an unknown label is reported as a warning and the
host arrives without a credential — say that, and let the user decide whether to
attach or create one. Existing hosts are untouched unless `--overwrite`, and
saved directories and tunnels are merged, never deleted by omission.

For a new machine the order matters: preview the import, have the user create
each named credential in their own terminal or the browser (`credential
add-password LABEL` and friends; you may create `agent` ones yourself), and
only then run `--apply`, so every host arrives with its credential attached.
Secrets never travel between machines; there is no sync for them.

## What you leave behind

Every `exec`, `reveal`, `connect`, tunnel `open`/`close`, and `credential
rotate` check is appended to a local audit log (`hoploom audit list`, newest
first). The log is evidence of what was attempted and what it returned, so when
the user asks "what did you do on that host", read it instead of reconstructing
from memory:

```bash
./scripts/hoploom audit list --alias web1 --json
./scripts/hoploom audit list --event reveal --limit 20
```

It never stores a secret: a reveal appears as a credential label and slot, and
credentials inside a recorded command line are masked. Never copy a value from a
command into a reply because it will "already be logged" — the mask is a safety
net, not a licence to pass secrets through command lines.

## Host-bound skills

`hoploom` remains the transport and credential boundary for every
managed host. Host-bound skills add environment-specific procedures without
making those procedures global. For example, a YuLab operations skill may be
bound to `YuLabServer`, `YuLabGNode01`, and related nodes; the same mechanism
works for any other host or host group; no environment alias or host-specific
skill name is hard-coded. `hoploom` itself is the deliberate
exception: it is the base transport skill for every managed host, so discovery
omits it and registration or refresh rejects it rather than treating it as
host-bound guidance.

`skill resolve` returns registry metadata and `applies_to` aliases, never the
skill body. A binding does not install a skill or grant remote authority. If
resolution reports `missing`, `invalid`, or `name_mismatch`, do not borrow
instructions from another path or host; report the routing failure.

## Modular plugins and remote file preview

Built-in Tier A (`declarative`) plugins cover bounded text and image previews
(`official.preview-text`, `official.preview-media`) plus common read-only host
services (`official.service-gpu`, `official.service-docker`,
`official.service-systemd`, `official.service-slurm`,
`official.service-webui-tunnel`). Official Tier B (`python_script`) catalog
plugins (`official.preview-archive`, `official.preview-data`,
`official.preview-document`) can be installed on demand with
`hoploom plugin install` and optional isolated environments via
`hoploom plugin deps-plan` / `deps-install`.

Rules for agents using plugins:

- Use plain `hoploom exec` for quick one-off checks. Reach for
  `hoploom plugin resolve` / `hoploom plugin run` when a matching service plugin
  is attached or the user asks for structured telemetry, and reach for
  `hoploom preview` for bounded remote file inspection.
- When creating a reusable plugin for a recurring workflow, prefer a read-only
  Tier A declarative draft (`hoploom plugin draft <key> ...`) with a 7-day
  default TTL, then validate it with `hoploom plugin verify <key>`.
- Never attempt to bypass SHA-256 approval for a Tier B `python_script` plugin:
  hand `hoploom plugin approve <key>` (or the **Plugins** view in `hoploom ui`)
  to the human so they review the script and approve its exact content hash.
- In MCP mode, `resolve_plugins` is local and read-only; `preview_file` and
  `invoke_plugin` require `--allow-remote` (and `ssh_exec` plugins also require
  `--allow-exec` plus a matching `--allow-command` glob); mutating plugin
  operations are always refused via MCP.
