# Quickstart

[Install Hoploom](installation.md) and [choose your task](scenarios.md).
Use the alias of a host you are authorized to access in place of `web1`.
In a source checkout run `./scripts/hoploom` or `scripts\hoploom.cmd`.
Choose the CLI or Web UI for each step. Follow one path through the first
successful login before trying the optional examples.

For return visits, use the [six task recipes](agent-tasks.md) for command,
file, tunnel and Agent workflows. [Safety and recovery](security.md#recover-a-connection)
covers credentials, import conflicts and transfers between devices.

## 1. Check the connecting device

```bash
hoploom doctor
```

A failed required check has an action under `next_steps`. For missing tools
start with `hoploom deps plan --feature core --json`. If the vault is locked,
[unlock it for your user](platforms.md) and rerun doctor. Optional warnings
for mounts, Mosh or GeoIP do not prevent an SSH check.
To use the local Web UI run `hoploom ui` and open **Hosts**.

## 2. Preview existing aliases or add one host

**Import personal hosts** opens the preview. Review aliases, endpoints and
jump hosts before choosing **Import hosts**. Choose **Review host** on the
result. Use only a trusted config. OpenSSH resolves it locally with `ssh -G`
and may evaluate its configured directives. Hoploom leaves the original
config unchanged. Wildcards are skipped.

```bash
hoploom server import
# After reviewing the plan
hoploom server import --apply
```

Conflicts are skipped by default. To keep both targets, give one a distinct
alias. To replace an endpoint, check its username, jumps and existing
credential binding before confirming replacement. Preview again if the
plan changed.

**No saved alias yet?** Use **Add host**. For a GPU node, enter a cluster
tag. To connect through a bastion, add the bastion first and use its alias
in **Jump hosts**. Skip the add command for an imported host.

```bash
hoploom server add web1 --hostname web1.example.com --username deploy
```

## 3. Choose the identity and save the binding

If your existing OpenSSH config already supplies the correct identity,
continue to step 4. Otherwise use **Edit → Credential** to select a saved
identity. **New credential** creates one. Save the identity, then select
**Save host** to bind it. The key file remains on this device. Passwords
and passphrases go to the OS vault.

For a password, enter it only at the hidden prompt in your own terminal.

```bash
hoploom credential add-password prod-password
hoploom server edit web1 --credential prod-password
```

For a private key use a local path. Omit `--store-passphrase` for a key
without a passphrase. Choose this path instead of adding a password.

```bash
hoploom credential add-key deploy-key \
  --key-path ~/.ssh/id_ed25519 --store-passphrase
hoploom server edit web1 --credential deploy-key
```

An Agent can route you to `hoploom ui --credential web1` for password entry.
Never send a secret in chat. [Learn how credential access works](security.md).

## 4. Verify the first login

Confirm the host and each jump. **Run check** signs in over SSH. In a
terminal run the equivalent command.

```bash
hoploom server test web1 --json
```

Check for `ok: true` or **Online** with the new observation time. Stop if
any step fails. A failed login can leave an older success time in the list.

- **Unknown or changed host key**. Verify the fingerprint through a trusted
  administrator or console. Update the correct known-hosts entry only after
  confirmation. A human can use interactive `hoploom connect web1` to review a
  first-use prompt if local policy permits it. Never disable verification.
- **Authentication failed**. Check the user and credential on the host, then
  test the identity under **Credentials**. Correct the local copy with
  `hoploom credential edit prod-password --replace-secret`. If the server
  password changed, use `hoploom credential rotate web1` to verify before saving.
- **Network error**. Review the VPN, hostname, port and jumps. Test the
  bastion before the destination. Use [troubleshooting](../references/troubleshooting.md)
  for more recovery steps.

## 5. Connect or execute when authorized

```bash
hoploom connect web1                # interactive shell
hoploom exec web1 -- uptime         # one command, args passed safely
hoploom exec web1 --shell -- 'df -h | sort -k5 -r | head'   # pipelines need --shell
```

Stream a file or script:

```bash
cat deploy.sh | hoploom exec web1 --stdin -- sh -s
cat build.tar.gz | hoploom exec web1 --stdin-binary -- sh -c 'cat > /tmp/build.tar.gz'
```

Run several commands without re-authenticating each time (macOS/Linux):

```bash
hoploom exec web1 --reuse 300 -- uptime   # keeps the connection alive 300 s
```

## 6. Optional: attach environment-specific Agent Skills

Discover local Skills, register one, and bind it only to the Hosts where its
guidance applies:

```bash
hoploom skill discover --json
hoploom skill add ~/.agents/skills/web-operations --server web1 --json
hoploom skill resolve web1 --json
```

Replace the example path with a candidate returned by `discover`. Discovery is
local and read-only. A binding makes a Skill eligible for that Host; normal
Skill trigger rules still decide whether it matches the task, and the binding
does not authorize remote changes. See
[ai-agents.md](ai-agents.md#host-specific-agent-skills).

## 7. Optional: the web UI

```bash
hoploom ui
```

Opens the local management interface with a one-time tokenized URL —
add/edit servers and credentials, discover and register Skills in the Skill
Library, manage a Host's Skill assignments, run tests, import config, and
reveal a stored secret after re-authentication. See [web-ui.md](web-ui.md).

## 8. Plain `ssh` still works

Every managed alias is rendered into `~/.ssh/ssh-server-manager.conf`, which
`Include`s your original `~/.ssh/config` at the end — so managed values win
while your existing defaults keep applying. To use managed aliases with plain
OpenSSH tools, point them at the rendered file:

```bash
ssh  -F ~/.ssh/ssh-server-manager.conf web1
scp  -F ~/.ssh/ssh-server-manager.conf ./file web1:/tmp/
rsync -e 'ssh -F ~/.ssh/ssh-server-manager.conf' -avz ./dir/ web1:/srv/dir/
```

Do **not** add `Include ~/.ssh/ssh-server-manager.conf` to your original
config — that would create an Include cycle, and `hoploom` will refuse to
render. Password/passphrase injection only happens through `hoploom`;
plain `ssh` prompts as usual.
