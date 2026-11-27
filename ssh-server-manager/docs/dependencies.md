# Local dependency management

Use a feature plan before installing anything:

```bash
hoploom deps plan --json
hoploom deps install --json
hoploom deps plan --feature mosh --json
hoploom deps install --feature mosh --json
hoploom deps plan --feature core --feature mount --json
hoploom doctor --json
```

The default is `core`. Repeat `--feature` to select multiple capabilities.
Dependency commands inspect and change only this machine. They never open the
host inventory or vault, install software on a remote server, or make a mount.

## Statuses and agent behavior

`plan` is read-only. It returns `ok: true` when it could generate a plan and
uses `ready` to show whether the selected features are usable. Each feature
has a status:

| Status | Meaning |
| --- | --- |
| `ready` | Reuse it; no installation is needed. |
| `installable` | The built-in automatic steps can be attempted. |
| `needs_attention` | A driver approval, administrator step, PATH/ownership repair, or local data file is needed. |
| `unsupported` | The platform does not support the requested capability. |
| `failed` | An automatic step failed or timed out; resolve the cause before retrying. |

`install` builds a fresh plan, runs each automatic step at most once, and
probes again. It exits `0` only when every selected feature is `ready`; it exits
`1` for any remaining manual, unsupported, or failed feature. Invalid arguments
exit `2`. The per-command timeout defaults to 600 seconds and accepts 1–1800.
Package-manager output is kept out of the report because custom index settings
can contain credentials. Results include only the command, return code, and a
bounded error code.

An agent should select the smallest feature set that satisfies the user's task.
It should complete automatic steps, stop unchanged retries when a result is
`needs_attention` or `unsupported`, and explain the concrete next step. A local
Mosh client still needs `mosh-server` and UDP connectivity on the host; a local
mount backend still needs a supported driver; GeoIP still needs a user-supplied
local database.

## Built-in choices

| Feature | Automatic choices | Manual boundary |
| --- | --- | --- |
| Core | Repairs a source checkout's `.venv`; for an already isolated install, uses uv or that environment's pip. On macOS/Linux it can use an existing Homebrew/apt/dnf manager for OpenSSH; on Windows it can use winget when available. | Global/system Python is repaired through its owner, never by silently installing into it. A broken source `.venv` is rebuilt only with `--rebuild`, after being archived. |
| Mosh | macOS Homebrew `mosh`; supported Linux distributions through apt-get or dnf. | Windows is unsupported; the host still needs `mosh-server`. |
| Mount | Linux `sshfs` or `fuse-sshfs`; macOS `gromgit/fuse/sshfs-mac` after macFUSE is active. | macFUSE, WinFsp and SSHFS-Win require driver/system approval and are reported as manual steps. |
| GeoIP | Installs `geoip2` only when a local MMDB exists and the reader is missing. | A CIDR CSV or licensed MMDB must already be supplied; no database is downloaded. |

Linux package selection uses the detected distribution family. Unknown or
unsupported distributions receive a manual instruction instead of a guessed
package command. Distribution installs use `sudo -n` when needed, so they never
wait for a password in an agent terminal. Homebrew runs without auto-update or
sudo.

## Recovering the Python environment

The dependency module itself uses only the standard library. If the main CLI
cannot import, run it from the Skill's `scripts/` directory:

```bash
python -m ssh_server_manager.dependencies plan --json
python -m ssh_server_manager.dependencies install --json
```

For a source checkout:

```bash
./scripts/bootstrap
./scripts/bootstrap --installer uv --python 3.13
./scripts/bootstrap --dev
./scripts/bootstrap --rebuild
```

Bootstrap prefers an existing uv, which can create the environment without
running `ensurepip`; otherwise it uses the selected Python's `venv` and `pip`.
`--python` applies when creating a new environment. `--dev` adds the test
extra. `--rebuild` moves the current `.venv` to a timestamped
`.venv.broken-*` directory before creating a replacement, so a failed recovery
does not erase evidence. Without `--rebuild`, an incomplete environment is
preserved and reported for inspection.

Every successful bootstrap verifies that the target interpreter belongs to the
checkout's `.venv`, installs into that exact interpreter, and runs a dependency
check. It never falls back to the system Python. Installer output is suppressed
in agent-facing reports.

## Recovery limits

The workflow cannot create a Python interpreter when no usable Python 3.10+
exists to start it. It also cannot approve a kernel/system extension, unlock a
credential store, or supply licensed GeoIP data. Those cases are returned as
explicit manual steps rather than being hidden behind repeated package-manager
attempts.
