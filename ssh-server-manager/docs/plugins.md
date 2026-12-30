# Modular plugins and file preview

Hoploom ships a built-in plugin engine for **remote file preview** and **host service inspections** (GPU, Docker, systemd, Slurm, Web UI tunnel hints, and custom integrations). Plugins run through the same managed OpenSSH transport, host-key checks, and OS credential vault as every other `hoploom` action, while keeping plugin code outside the core process and away from secrets.

## Two execution tiers

Every plugin is declared by a `plugin.yaml` manifest (`api_version: hoploom.plugin/v1`) and belongs to one of two tiers:

| Tier | Runtime | Trust & approval | Typical use |
| --- | --- | --- | --- |
| **Tier A (`declarative`)** | Built-in pure-Python parser (`delimited_text`, `regex_table`, `json`, `lines`, `raw_text`, `media_bytes`, `tunnel_hint`) | No arbitrary code; runs once enabled or active | Text/image previewers, structured CLI/service monitors (`nvidia-smi`, `docker ps`, `systemctl`, `squeue`) |
| **Tier B (`python_script`)** | Isolated child process `<python> -I <entrypoint>` with sanitized env | Requires explicit human SHA-256 directory approval (`hoploom plugin approve` or Web UI) before execution | Heavy binary/data previewers (Parquet, HDF5, PDF, Office, archives) and custom parsers |

Every operation follows a **Fetch -> Transform -> Render** pipeline:

1. **Fetch (Hoploom core)** — Hoploom executes the declared `data_source` (`file_slice`, `file_stage`, `ssh_exec`, or `local_metadata`) over the managed SSH/SFTP path. Vault credentials never leave core.
2. **Transform (plugin runtime)** — Tier A parses bounded output in core; Tier B spawns a stateless child process with `stdin` JSON payload, zero SSH/vault credentials, and a bounded output cap.
3. **Render (CLI / Web / MCP)** — The plugin emits a typed list of `ViewBlock` elements (`table`, `metrics`, `kv`, `code`, `markdown`, `image`, `callout`, `tunnel_hint`, `text`) rendered natively in the terminal, in the React Web UI, or returned as JSON over CLI/MCP.

## Built-in and official plugins

### Built-in (Tier A, zero external dependencies)

Synced automatically into the local registry:

- `official.preview-text` — Bounded UTF-8 text, log, JSON, YAML, Markdown, CSV/TSV samples and source code with offset paging.
- `official.preview-media` — PNG, JPEG, GIF, WebP, BMP, and SVG preview with pure-Python image dimensions and safe `data:`/`blob:` rendering.
- `official.service-gpu` — Read-only `nvidia-smi` GPU utilization, memory, and temperature telemetry.
- `official.service-docker` — Read-only `docker ps` container overview.
- `official.service-systemd` — Read-only `systemctl` failed/active unit inspection.
- `official.service-slurm` — Read-only `squeue` / `sinfo` cluster queue and partition status.
- `official.service-webui-tunnel` — Local metadata helper that generates copyable `hoploom tunnel add/open` hints for remote web UIs (Jupyter, TensorBoard, MLflow, etc.) without opening any connection.

### Official heavy-data catalog (Tier B, install on demand)

Installed explicitly with `hoploom plugin install <key>` (or from **Plugins → Catalog** in the Web UI), with optional isolated Python environments under `<SSM_DATA_DIR>/plugins/envs/`:

- `official.preview-archive` — Bounded listing of `.zip`, `.tar`, `.tar.gz`, `.tgz`, `.tar.bz2`, and `.tar.xz` archives without extracting files to disk.
- `official.preview-data` — Tabular and tensor previews for `.csv`, `.tsv`, `.jsonl`, `.parquet`, `.npy`, `.npz`, `.h5`/`.hdf5`, and `.pt`/`.pth` (metadata/header safe inspection).
- `official.preview-document` — Page-bounded text/table previews for `.pdf`, `.docx`, and `.xlsx`.

Check and install optional Python dependencies for a Tier B plugin without touching your global Python or Hoploom's own venv:

```bash
hoploom plugin deps-plan official.preview-data --json
hoploom plugin deps-install official.preview-data --json
```

Hoploom prefers `uv` when present and falls back to `python -m venv` + `pip`. In offline environments it reports structured `needs_attention` instructions instead of failing ambiguously.

## Remote file preview

Preview a remote file explicitly from the CLI or from the **Files** page in the Web UI:

```bash
hoploom preview web1:/var/log/nginx/access.log --max-bytes 65536
hoploom preview lab-gpu:/data/results.parquet --plugin official.preview-data --json
```

### CSV, TSV and analysis scripts

Use `hoploom preview lab-gpu:/data/results.tsv --plugin official.preview-text --json`
to choose the built-in reader even if an optional plugin has higher priority.
It can append a `table` to the original `code` block when the slice begins at
byte zero. It accepts UTF-8, a leading BOM, quoted delimiters and multiline
fields. Embedded tabs and line breaks become spaces in the grid. Use the source
to inspect the original characters.

The first nonempty record supplies distinct column labels. The sample includes
at most 200 data rows, 32 columns, 64 characters per label and 512 characters
per field. A cut-off record is omitted. Ambiguous headers, inconsistent widths
and malformed input can leave only the source. Both blocks share one read.
Table `total_rows` is the sample size. Check the table's `truncated` field even
when the entire file fit in the byte limit. Formulas remain text. The reader
shows `.R`, `.Rmd` and `.qmd` as source and never executes their contents.

### Remote reads

- **Dual-channel slicing (`file_slice`)**: When the host's shell shares SFTP's filesystem namespace, a bounded remote Python reader seeks directly to the requested slice (`head` / `tail`) and reads at most `max_bytes` bytes. On SFTP-only or jailed hosts, Hoploom falls back to bounded read-only SFTP staging for files within the cap, and fails explicitly with `range_unsupported_on_sftp_only_host` for oversized files rather than downloading the entire file.
- **Read-only staging (`file_stage`)**: Binary previewers stage up to the plugin's declared `max_bytes` ceiling into an ephemeral per-request directory inside the private runtime directory (`0700`) and clean it up immediately when the request ends or disconnects.
- **No implicit reads**: Opening the Files page, listing directories, or selecting a row never calls `/files/preview`. Opening a preview, requesting another file or range, switching previewers and refreshing are explicit reads. Table filters, sorting and switching to source stay local.

## Agent drafts and human approval

Agents and users can iterate on custom plugins in a safe lifecycle:

```text
draft (7-day TTL)  --->  verify  --->  approve (Tier B SHA-256 lock)  --->  promote (active)
```

```bash
# 1. Scaffold a read-only Tier A draft plugin under <SSM_DATA_DIR>/plugins/drafts/
hoploom plugin draft custom.my-monitor --name "My Monitor" --argv uptime --json

# 2. Validate manifest schema, limits, and static AST warnings (Tier B)
hoploom plugin verify custom.my-monitor --json

# 3. For Tier B python_script plugins, a human approves the exact directory SHA-256
hoploom plugin approve custom.my-monitor

# 4. Promote an approved draft into workspace/ as a permanent active plugin
hoploom plugin promote custom.my-monitor --json

# Clean up expired drafts (default TTL: 7 days)
hoploom plugin prune-drafts --json
```

If any file inside a Tier B plugin directory changes after approval, its computed `content_sha256` diverges from `approved_sha256`, its status becomes `approval_required`, and execution is refused until a human re-verifies and re-approves the new hash. Symlinks inside plugin directories are refused during hashing and verification.

## Manifest overview (`plugin.yaml`)

```yaml
api_version: hoploom.plugin/v1
key: custom.redis-info
name: Redis Status
version: 1.0.0
description: Inspect read-only Redis memory and client counters.
tier: declarative
priority: 50
capabilities:
  - kind: host.service
    operations:
      - id: summary
        title: Redis summary
        read_only: true
        data_source:
          kind: ssh_exec
          argv: ["redis-cli", "INFO", "memory"]
          timeout_seconds: 10
          max_output_bytes: 131072
        transform:
          parser: delimited_text
          delimiter: ":"
          columns: ["Metric", "Value"]
          view:
            kind: table
            title: Redis Memory
```

Key manifest rules enforced by the validator:

- `plugin.yaml` is parsed with YAML anchors/aliases disabled and nesting depth capped.
- `file.previewer` plugins are capped to `file_slice`, `file_stage`, or `local_metadata` data sources — they can never request `ssh_exec` or mutating operations.
- Per-host plugin `config` rejects secret-like keys (`password`, `passphrase`, `token`, `secret`, `private_key`, etc.).

## Export and import

Plugin metadata and manifests export separately from host inventory so `hoploom export` (`ssh-server-manager.export` v1) stays byte-compatible:

```bash
hoploom plugin export --output plugins.json
hoploom plugin import plugins.json           # preview
hoploom plugin import plugins.json --apply   # import (never auto-approves Tier B)
```

See [CLI reference](cli.md), [Web UI](web-ui.md), [Backend API](backend.md), [Security model](security.md), and [Agent safety rules](../references/security.md) for full details.
