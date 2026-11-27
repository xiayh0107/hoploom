"""Move the inventory between machines as a file a git history can diff.

What travels: host profiles, their saved working directories, and their
forwarding profiles. What never travels: secrets, credential identifiers, and
anything observed remotely (facts, last check results, resolved IPs, host keys).
Those describe one machine's keychain and one moment's network, so copying them
would be either dangerous or wrong.

A host's credential is exported as a *label* — a name the human chose — and on
import it is attached only when a credential with that label already exists on
the destination machine. A missing credential is reported, never invented.

The document is deterministic: hosts sorted by alias, a fixed key order, no
timestamps. Exporting the same inventory twice produces byte-identical output, so
a commit shows real changes instead of churn.
"""

from __future__ import annotations

import json
import os
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from .credential_lock import credential_lock
from .db import ConflictError, Database, DatabaseError, NotFoundError
from .validation import ValidationError, validate_alias

FORMAT = "ssh-server-manager.export"
VERSION = 1

HOST_FIELDS = (
    "alias",
    "hostname",
    "port",
    "username",
    "proxy_jumps",
    "tags",
    "notes",
    "source",
    "geo",
    "credential",
)
PATH_FIELDS = ("label", "path", "notes")
TUNNEL_FIELDS = (
    "name",
    "kind",
    "bind_host",
    "bind_port",
    "remote_host",
    "remote_port",
    "notes",
)
TOP_LEVEL_FIELDS = ("format", "version", "hosts")


def export_document(database: Database) -> dict[str, Any]:
    """Build the portable document for the current inventory."""
    hosts: list[dict[str, Any]] = []
    for host in sorted(database.list_servers(), key=lambda item: item["alias"].casefold()):
        paths = [
            {field: item.get(field) or "" for field in PATH_FIELDS}
            for item in sorted(
                database.list_server_paths(host["id"]), key=lambda entry: entry["label"].casefold()
            )
        ]
        tunnels = [
            {field: item.get(field) for field in TUNNEL_FIELDS}
            for item in sorted(
                database.list_tunnels(host["id"]), key=lambda entry: entry["name"].casefold()
            )
        ]
        hosts.append(
            {
                "alias": host["alias"],
                "hostname": host["hostname"],
                "port": host["port"],
                "username": host["username"],
                "proxy_jumps": list(host["proxy_jumps"]),
                "tags": list(host["tags"]),
                "notes": host["notes"],
                "source": host["source"],
                "geo": host.get("geo"),
                # A label, never an id: ids name rows in *this* database, and the
                # secret itself lives in this machine's keychain.
                "credential": host.get("credential_label"),
                "paths": paths,
                "tunnels": tunnels,
            }
        )
    return {"format": FORMAT, "version": VERSION, "hosts": hosts}


def dump_document(document: dict[str, Any]) -> str:
    """Render the document with a stable layout so diffs stay readable."""
    return json.dumps(document, indent=2, ensure_ascii=False, sort_keys=False) + "\n"


def write_document(document: dict[str, Any], destination: str | Path) -> Path:
    path = Path(destination).expanduser()
    if path.exists() and path.is_dir():
        raise ValidationError(f"export destination is a directory: {path}")
    if not path.parent.is_dir():
        raise ValidationError(f"export destination directory does not exist: {path.parent}")
    temporary = path.with_name(path.name + ".tmp")
    # The document holds no secrets, but it names hosts and users, so it is
    # written privately and only widened by the user if they choose to.
    descriptor = os.open(str(temporary), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(dump_document(document))
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    os.replace(temporary, path)
    return path


def load_document(source: str | Path) -> dict[str, Any]:
    """Read and structurally validate an export file."""
    path = Path(source).expanduser()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ValidationError(f"export file does not exist: {path}") from exc
    except OSError as exc:
        raise ValidationError(f"cannot read export file {path}: {exc}") from exc
    return load_document_text(text, origin=str(path))


def load_document_text(text: str, *, origin: str = "standard input") -> dict[str, Any]:
    """Validate an export document that was already read (a pipe, a test)."""
    try:
        document = json.loads(text)
    except ValueError as exc:
        raise ValidationError(f"export file is not valid JSON: {origin}") from exc
    if not isinstance(document, dict):
        raise ValidationError("export file must contain a JSON object")
    unknown = sorted(set(document) - set(TOP_LEVEL_FIELDS) - {"servers"})
    if unknown:
        raise ValidationError(f"export file has unknown top-level fields: {', '.join(unknown)}")
    if document.get("format") != FORMAT:
        raise ValidationError(
            f"not a {FORMAT} file (found format={document.get('format')!r})"
        )
    version = document.get("version")
    if version != VERSION:
        raise ValidationError(
            f"export format version {version!r} is not supported (this build reads {VERSION})"
        )
    hosts = document.get("hosts", document.get("servers"))
    if not isinstance(hosts, list):
        raise ValidationError("export file must contain a 'hosts' array")
    seen: set[str] = set()
    for index, entry in enumerate(hosts):
        if not isinstance(entry, dict):
            raise ValidationError(f"host #{index + 1} is not an object")
        unknown = sorted(set(entry) - set(HOST_FIELDS) - {"paths", "tunnels"})
        if unknown:
            raise ValidationError(
                f"host #{index + 1} has unknown fields: {', '.join(unknown)}"
            )
        alias = validate_alias(str(entry.get("alias", "")))
        key = alias.casefold()
        if key in seen:
            raise ValidationError(f"export file lists the host {alias} twice")
        seen.add(key)
        if not str(entry.get("hostname", "")).strip():
            raise ValidationError(f"host {alias} has no hostname")
        if not str(entry.get("username", "")).strip():
            raise ValidationError(f"host {alias} has no username")
        for field in ("paths", "tunnels"):
            value = entry.get(field, [])
            if not isinstance(value, list):
                raise ValidationError(f"host {alias}: '{field}' must be an array")
            allowed = PATH_FIELDS if field == "paths" else TUNNEL_FIELDS
            for item in value:
                if not isinstance(item, dict):
                    raise ValidationError(f"host {alias}: each {field} entry must be an object")
                extra = sorted(set(item) - set(allowed))
                if extra:
                    raise ValidationError(
                        f"host {alias}: unknown {field} fields: {', '.join(extra)}"
                    )
    return {"format": FORMAT, "version": VERSION, "hosts": hosts}


def _binding_locks(database: Database, *credential_ids: str | None) -> ExitStack:
    """Serialize a host's credential binding with other credential operations.

    The same per-credential lock guards edits, tests and rotations, so an
    import cannot make a credential shared while a rotation is deciding whether
    it may be updated in place.
    """
    stack = ExitStack()
    try:
        for identifier in sorted({item for item in credential_ids if item}):
            stack.enter_context(credential_lock(database.path, identifier))
    except BaseException:
        stack.close()
        raise
    return stack


def _host_payload(entry: dict[str, Any], credential_id: str | None) -> dict[str, Any]:
    """Only the fields the file actually states.

    A field the document omits is not the same as a field it sets to empty: a
    hand-written file with just an alias and a port must not erase the notes
    somebody wrote on this machine. Presence, not parsing, decides what is
    authoritative.
    """
    payload: dict[str, Any] = {
        "alias": entry["alias"],
        "hostname": entry["hostname"],
        "username": entry["username"],
    }
    for field in ("port", "proxy_jumps", "tags", "notes", "source"):
        if field in entry and entry[field] is not None:
            payload[field] = list(entry[field]) if field in {"proxy_jumps", "tags"} else entry[field]
    # geo is deliberately not part of the profile payload: a stored location can
    # carry source "geoip", which the ordinary profile write path refuses (only a
    # human may assert a manual location through it). It is applied afterwards
    # through the resolver's own entry point, so an export round-trips without
    # weakening that rule.
    if credential_id is not None:
        payload["credential_id"] = credential_id
    return payload


def _compare(current: dict[str, Any], payload: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    """What actually differs between the stored host and the file's host."""
    changes: dict[str, Any] = {}
    for field, value in payload.items():
        if field in {"alias", "credential_id"}:
            continue
        if current.get(field) != value:
            changes[field] = value
    if "credential_id" in payload and current.get("credential_id") != payload["credential_id"]:
        changes["credential_id"] = payload["credential_id"]
    if entry.get("geo") is not None and current.get("geo") != entry["geo"]:
        changes["geo"] = entry["geo"]
    return changes


def _apply_geo(database: Database, alias: str, geo: dict[str, Any] | None) -> None:
    """Store a location through the resolver path, which understands both sources."""
    if geo is None:
        return
    database.set_server_geo(alias, geo, overwrite_manual=True)


def preview(document: dict[str, Any], database: Database) -> dict[str, Any]:
    """Decide, without writing anything, what applying this file would do."""
    existing = {host["alias"].casefold(): host for host in database.list_servers()}
    known_credentials = {
        credential["label"].casefold(): credential["id"]
        for credential in database.list_credentials()
    }
    existing_tunnels = {
        entry["name"].casefold(): entry for entry in database.list_tunnels()
    }
    actions: list[dict[str, Any]] = []
    warnings: list[dict[str, str]] = []
    for entry in document["hosts"]:
        alias = entry["alias"]
        label = entry.get("credential")
        credential_id = None
        if label:
            credential_id = known_credentials.get(str(label).casefold())
            if credential_id is None:
                warnings.append(
                    {
                        "alias": alias,
                        "message": (
                            f"credential '{label}' does not exist on this machine, so the host "
                            "is imported without one; create it before --apply "
                            f"(hoploom credential add-password '{label}', or add-key / add-agent) "
                            f"or attach it later with hoploom server edit {alias} --credential '{label}'"
                        ),
                    }
                )
        payload = _host_payload(entry, credential_id)
        current = existing.get(alias.casefold())
        if current is None:
            actions.append({"alias": alias, "action": "create", "host": payload})
        else:
            changes = _compare(current, payload, entry)
            if not changes:
                actions.append({"alias": alias, "action": "unchanged"})
            else:
                actions.append(
                    {
                        "alias": alias,
                        "action": "update",
                        # geo is written separately, so it must not travel in the
                        # column update where it would be refused.
                        "changes": {key: value for key, value in changes.items() if key != "geo"},
                        "geo": entry.get("geo"),
                        "host": payload,
                        "host_id": current["id"],
                    }
                )
        for tunnel in entry.get("tunnels", []) or []:
            name = str(tunnel.get("name") or "")
            clash = existing_tunnels.get(name.casefold())
            if clash is not None and clash["server"].casefold() != alias.casefold():
                warnings.append(
                    {
                        "alias": alias,
                        "message": (
                            f"tunnel name '{name}' is already used by host "
                            f"{clash['server']}; it is not imported"
                        ),
                    }
                )
    counts: dict[str, int] = {}
    for action in actions:
        counts[action["action"]] = counts.get(action["action"], 0) + 1
    return {
        "ok": True,
        "format": document["format"],
        "version": document["version"],
        "hosts": actions,
        "counts": counts,
        "warnings": warnings,
    }


def apply(
    document: dict[str, Any], database: Database, *, overwrite: bool = False
) -> dict[str, Any]:
    """Write the file's hosts, directories, and forwards into the inventory.

    Directories and tunnels are merged rather than replaced: an export file may
    omit something that exists here, and silently deleting a human's saved
    directory because it was missing from a file is not a recoverable surprise.
    """
    plan = preview(document, database)
    created: list[str] = []
    updated: list[str] = []
    # "skipped" is a conflict (it exists and --overwrite was not given);
    # "unchanged" means the file and the inventory already agree. Reporting them
    # separately keeps a repeated import from looking like a refusal.
    skipped: list[str] = []
    unchanged: list[str] = []
    errors: list[dict[str, str]] = []
    for action, entry in zip(plan["hosts"], document["hosts"]):
        alias = entry["alias"]
        try:
            if action["action"] == "create":
                with _binding_locks(database, action["host"].get("credential_id")):
                    database.create_server(**action["host"])
                created.append(database.get_server(alias)["alias"])
                _apply_geo(database, alias, entry.get("geo"))
            elif action["action"] == "update":
                if not overwrite:
                    skipped.append(alias)
                    continue
                if "credential_id" in action["changes"]:
                    current = database.get_server(action["host_id"])["credential_id"]
                    locks = _binding_locks(database, current, action["changes"]["credential_id"])
                else:
                    locks = _binding_locks(database)
                with locks:
                    database.update_server(action["host_id"], **action["changes"])
                _apply_geo(database, alias, entry.get("geo"))
                updated.append(alias)
            else:
                unchanged.append(alias)
        except (ValidationError, ConflictError, DatabaseError) as exc:
            errors.append({"alias": alias, "message": str(exc)})
            continue
        if action["action"] == "update" and not overwrite:
            continue
        try:
            _apply_children(database, alias, entry)
        except (ValidationError, ConflictError, DatabaseError) as exc:
            errors.append({"alias": alias, "message": str(exc)})
    return {
        "ok": not errors,
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "unchanged": unchanged,
        "errors": errors,
        "warnings": plan["warnings"],
        "counts": plan["counts"],
    }


def _apply_children(database: Database, alias: str, entry: dict[str, Any]) -> None:
    server = database.get_server(alias)
    for item in entry.get("paths", []) or []:
        label = str(item.get("label") or "")
        if not label:
            raise ValidationError(f"host {alias}: a saved directory has no label")
        try:
            current = database.get_server_path(server["id"], label)
        except NotFoundError:
            database.create_server_path(
                server["id"],
                label=label,
                path=item.get("path"),
                notes=item.get("notes"),
            )
            continue
        if (
            current["path"] != item.get("path")
            or (current["notes"] or "") != (item.get("notes") or "")
        ):
            database.update_server_path(
                server["id"], current["id"], path=item.get("path"), notes=item.get("notes")
            )
    for item in entry.get("tunnels", []) or []:
        name = str(item.get("name") or "")
        if not name:
            raise ValidationError(f"host {alias}: a tunnel profile has no name")
        try:
            database.get_tunnel(name)
        except NotFoundError:
            database.create_tunnel(
                server["id"],
                name=name,
                kind=item.get("kind") or "local",
                bind_host=item.get("bind_host"),
                bind_port=item.get("bind_port"),
                remote_host=item.get("remote_host"),
                remote_port=item.get("remote_port"),
                notes=item.get("notes"),
            )


# --- plugin bundle export/import (kept isolated from ssh-server-manager.export v1) ---

PLUGIN_BUNDLE_FORMAT = "hoploom.plugins.export"
PLUGIN_BUNDLE_VERSION = 1


def export_plugin_bundle(database: Database) -> dict[str, Any]:
    """Deterministically export workspace plugins and host bindings without secrets or approvals."""
    from .plugin_manifest import MAX_PLUGIN_TREE_BYTES, MAX_PLUGIN_TREE_FILES

    workspace_plugins: list[dict[str, Any]] = []
    bindings: list[dict[str, Any]] = []

    all_plugins = sorted(database.list_plugins(), key=lambda item: item["plugin_key"].casefold())
    for plugin in all_plugins:
        for server in sorted(plugin.get("servers", []), key=lambda item: item["alias"].casefold()):
            bindings.append(
                {
                    "alias": server["alias"],
                    "plugin_key": plugin["plugin_key"],
                    "config": server.get("config", {}),
                }
            )
        if plugin["origin"] != "workspace" or not plugin.get("root_path"):
            continue
        root = Path(plugin["root_path"])
        if not root.is_dir() or root.is_symlink():
            continue
        files: dict[str, str] = {}
        total_bytes = 0
        for current, dirs, filenames in os.walk(root.resolve(), followlinks=False):
            current_path = Path(current)
            dirs[:] = sorted(d for d in dirs if d != "__pycache__" and not (current_path / d).is_symlink())
            for filename in sorted(filenames):
                if filename == ".DS_Store" or filename.endswith(".pyc"):
                    continue
                candidate = current_path / filename
                if candidate.is_symlink() or not candidate.is_file():
                    continue
                data = candidate.read_bytes()
                total_bytes += len(data)
                if total_bytes > MAX_PLUGIN_TREE_BYTES or len(files) >= MAX_PLUGIN_TREE_FILES:
                    raise ValidationError(f"workspace plugin {plugin['plugin_key']!r} exceeds export size bounds")
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise ValidationError(
                        f"workspace plugin {plugin['plugin_key']!r} contains non-UTF-8 file {filename!r}"
                    ) from exc
                rel = candidate.relative_to(root.resolve()).as_posix()
                files[rel] = text
        workspace_plugins.append(
            {
                "plugin_key": plugin["plugin_key"],
                "files": dict(sorted(files.items())),
            }
        )

    bindings.sort(key=lambda item: (item["alias"].casefold(), item["plugin_key"].casefold()))
    return {
        "format": PLUGIN_BUNDLE_FORMAT,
        "version": PLUGIN_BUNDLE_VERSION,
        "workspace_plugins": workspace_plugins,
        "host_bindings": bindings,
    }


def load_plugin_bundle_text(text: str, *, origin: str = "standard input") -> dict[str, Any]:
    from .validation import validate_plugin_config, validate_plugin_key

    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise ValidationError(f"plugin bundle is not valid JSON: {origin}") from exc
    if not isinstance(doc, dict):
        raise ValidationError("plugin bundle must be a JSON object")
    extra = sorted(set(doc) - {"format", "version", "workspace_plugins", "host_bindings"})
    if extra:
        raise ValidationError(f"plugin bundle has unknown fields: {', '.join(extra)}")
    if doc.get("format") != PLUGIN_BUNDLE_FORMAT:
        raise ValidationError(f"not a {PLUGIN_BUNDLE_FORMAT} bundle")
    if doc.get("version") != PLUGIN_BUNDLE_VERSION:
        raise ValidationError(f"unsupported plugin bundle version: {doc.get('version')!r}")

    raw_plugins = doc.get("workspace_plugins", [])
    raw_bindings = doc.get("host_bindings", [])
    if not isinstance(raw_plugins, list) or not isinstance(raw_bindings, list):
        raise ValidationError("workspace_plugins and host_bindings must be arrays")

    cleaned_plugins: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for item in raw_plugins:
        if not isinstance(item, dict):
            raise ValidationError("each workspace_plugins entry must be an object")
        key = validate_plugin_key(str(item.get("plugin_key", "")))
        if key.casefold() in seen_keys:
            raise ValidationError(f"duplicate plugin_key in bundle: {key}")
        seen_keys.add(key.casefold())
        files = item.get("files")
        if not isinstance(files, dict) or "plugin.yaml" not in files:
            raise ValidationError(f"workspace plugin {key!r} must include a files map with plugin.yaml")
        cleaned_files: dict[str, str] = {}
        for rel, content in files.items():
            if not isinstance(rel, str) or not isinstance(content, str):
                raise ValidationError(f"workspace plugin {key!r} file entries must be strings")
            if rel.startswith(("/", "\\")) or ".." in Path(rel).parts or ":" in rel:
                raise ValidationError(f"unsafe relative file path in plugin bundle: {rel!r}")
            cleaned_files[rel] = content
        cleaned_plugins.append({"plugin_key": key, "files": cleaned_files})

    cleaned_bindings: list[dict[str, Any]] = []
    for entry in raw_bindings:
        if not isinstance(entry, dict):
            raise ValidationError("each host_bindings entry must be an object")
        alias = validate_alias(str(entry.get("alias", "")))
        key = validate_plugin_key(str(entry.get("plugin_key", "")))
        config = validate_plugin_config(entry.get("config"))
        cleaned_bindings.append({"alias": alias, "plugin_key": key, "config": config})

    return {
        "format": PLUGIN_BUNDLE_FORMAT,
        "version": PLUGIN_BUNDLE_VERSION,
        "workspace_plugins": cleaned_plugins,
        "host_bindings": cleaned_bindings,
    }


def load_plugin_bundle(source: str | Path) -> dict[str, Any]:
    path = Path(source).expanduser()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError(f"cannot read plugin bundle {path}: {exc}") from exc
    return load_plugin_bundle_text(text, origin=str(path))


def import_plugin_bundle(
    document: dict[str, Any],
    database: Database,
    *,
    apply: bool = False,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Preview or import workspace plugins and host bindings (never auto-approving Tier B)."""
    import shutil
    import tempfile

    from .paths import ensure_private_dir, plugin_workspace_dir
    from .plugin_manifest import compute_directory_sha256, load_manifest_file

    existing_plugins = {p["plugin_key"].casefold(): p for p in database.list_plugins()}
    existing_hosts = {h["alias"].casefold(): h for h in database.list_servers()}

    plugin_actions: list[dict[str, Any]] = []
    binding_actions: list[dict[str, Any]] = []
    warnings: list[str] = []
    created: list[str] = []
    updated: list[str] = []
    skipped: list[str] = []

    for item in document["workspace_plugins"]:
        key = item["plugin_key"]
        current = existing_plugins.get(key.casefold())
        # Validate manifest + tree in a temp staging directory before writing anywhere.
        with tempfile.TemporaryDirectory(prefix="ssm-plugin-import-") as tmp:
            stage = Path(tmp) / key
            stage.mkdir(parents=True, exist_ok=True)
            for rel, content in item["files"].items():
                dest = stage / Path(*rel.split("/"))
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content, encoding="utf-8")
            manifest = load_manifest_file(stage / "plugin.yaml")
            if manifest["key"].casefold() != key.casefold():
                raise ValidationError(f"bundle key {key!r} does not match plugin.yaml key {manifest['key']!r}")
            digest = compute_directory_sha256(stage)

            if current is not None and current["origin"] == "builtin":
                warnings.append(f"plugin {key!r} is a builtin plugin and cannot be overwritten")
                skipped.append(key)
                plugin_actions.append({"plugin_key": key, "action": "skip", "reason": "builtin"})
                continue
            action = "create" if current is None else ("update" if overwrite else "skip")
            plugin_actions.append({"plugin_key": key, "action": action, "tier": manifest["tier"]})
            if not apply:
                continue
            if action == "skip":
                skipped.append(key)
                continue
            target_dir = plugin_workspace_dir() / key
            if target_dir.exists():
                shutil.rmtree(target_dir)
            shutil.copytree(stage, target_dir, symlinks=False)
            ensure_private_dir(target_dir)
            # Never auto-approve Tier B plugins on import: a human on the destination machine must approve.
            database.upsert_plugin(
                plugin_key=manifest["key"],
                name=manifest["name"],
                version=manifest["version"],
                tier=manifest["tier"],
                origin="workspace",
                lifecycle="active",
                manifest=manifest,
                root_path=str(target_dir.resolve()),
                content_sha256=digest,
                expires_at=None,
            )
            if manifest["tier"] == "python_script":
                database.update_plugin_state(manifest["key"], clear_approved_sha256=True)
                warnings.append(
                    f"imported Tier B plugin {manifest['key']!r} requires local human approval "
                    f"('hoploom plugin approve {manifest['key']}')"
                )
            (created if action == "create" else updated).append(key)

    known_plugins = {p["plugin_key"].casefold(): p for p in database.list_plugins()}
    for entry in document["host_bindings"]:
        alias = entry["alias"]
        key = entry["plugin_key"]
        if alias.casefold() not in existing_hosts:
            warnings.append(f"host {alias!r} does not exist on this machine; binding to {key!r} skipped")
            binding_actions.append({"alias": alias, "plugin_key": key, "action": "skip", "reason": "host_missing"})
            continue
        if key.casefold() not in known_plugins and key.casefold() not in {p["plugin_key"].casefold() for p in document["workspace_plugins"]}:
            warnings.append(f"plugin {key!r} is not installed on this machine; binding for {alias!r} skipped")
            binding_actions.append({"alias": alias, "plugin_key": key, "action": "skip", "reason": "plugin_missing"})
            continue
        binding_actions.append({"alias": alias, "plugin_key": key, "action": "attach"})
        if apply and key.casefold() in known_plugins:
            database.attach_plugin(key, [alias], config=entry["config"])

    return {
        "ok": True,
        "applied": apply,
        "format": PLUGIN_BUNDLE_FORMAT,
        "version": PLUGIN_BUNDLE_VERSION,
        "plugins": plugin_actions,
        "bindings": binding_actions,
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "warnings": warnings,
    }
