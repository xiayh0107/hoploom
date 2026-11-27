"""Plugin lifecycle, resolution, approval, drafting, and execution facade.

All four surfaces—Web UI, dsh-hoploom, CLI, and MCP—route plugin operations
through ``PluginService``. Opening host metadata or resolving matching plugins
never opens SSH/SFTP connections or accesses the credential vault.
"""

from __future__ import annotations

import ast
import fnmatch
import json
import os
import posixpath
import secrets
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from . import audit
from .db import ConflictError, Database, DatabaseError, NotFoundError
from .paths import (
    builtin_plugins_dir,
    ensure_private_dir,
    official_plugins_dir,
    plugin_drafts_dir,
    plugin_installed_dir,
    plugin_stage_dir,
    plugin_workspace_dir,
    plugins_dir,
    remove_tree_best_effort,
)
from .plugin_env import PluginEnvManager
from .plugin_manifest import (
    PluginApprovalError,
    PluginDependencyError,
    PluginError,
    PluginExecutionError,
    PluginTooLargeError,
    PluginUnsupportedError,
    compute_directory_sha256,
    find_operation,
    load_manifest_file,
    manifest_capabilities,
    manifest_has_mutating,
    parse_manifest_text,
)
from .plugin_runtime import (
    render_argv,
    run_declarative_transform,
    run_python_script_plugin,
    validate_operation_params,
)
from .remote_files import validate_web_file_path
from .ssh_runner import FileOperationError, SSHError, SSHRunner
from .validation import (
    ValidationError,
    validate_plugin_config,
    validate_plugin_key,
    validate_plugin_operation_id,
)


DEFAULT_DRAFT_TTL_DAYS = 7
MAX_DRAFT_TTL_DAYS = 90
DEFAULT_PREVIEW_MAX_BYTES = 10 * 1024 * 1024

_RISKY_AST_MODULES = frozenset({"ctypes", "keyring", "socket", "http", "urllib", "requests", "subprocess"})


class PluginService:
    """Coordinate plugin discovery, approval, isolated envs, and execution."""

    def __init__(
        self,
        database: Database,
        runner: Callable[[], SSHRunner],
        *,
        env_manager: PluginEnvManager | None = None,
    ) -> None:
        self.database = database
        self.runner = runner
        self.envs = env_manager or PluginEnvManager()
        self._builtin_cache: list[dict[str, Any]] | None = None
        self._sync_lock = threading.Lock()

    # --- builtin & official catalog ----------------------------------------------

    def _load_bundled_manifests(self, base: Path) -> list[tuple[Path, dict[str, Any], str]]:
        if not base.is_dir():
            return []
        loaded: list[tuple[Path, dict[str, Any], str]] = []
        for entry in sorted(base.iterdir(), key=lambda p: p.name.casefold()):
            manifest_file = entry / "plugin.yaml"
            if not entry.is_dir() or not manifest_file.is_file():
                continue
            manifest = load_manifest_file(manifest_file)
            digest = compute_directory_sha256(entry)
            loaded.append((entry, manifest, digest))
        return loaded

    def sync_builtins(self) -> list[dict[str, Any]]:
        """Ensure bundled zero-dependency builtin plugins exist in the database."""
        with self._sync_lock:
            bundled = self._load_bundled_manifests(builtin_plugins_dir())
            existing_by_key = {
                item["plugin_key"].casefold(): item for item in self.database.list_plugins(origin="builtin")
            }
            for _root, manifest, digest in bundled:
                key_cf = manifest["key"].casefold()
                current = existing_by_key.get(key_cf)
                if (
                    current is not None
                    and current["version"] == manifest["version"]
                    and current["content_sha256"] == digest
                    and current["manifest"] == manifest
                ):
                    continue
                try:
                    self.database.upsert_plugin(
                        plugin_key=manifest["key"],
                        name=manifest["name"],
                        version=manifest["version"],
                        tier=manifest["tier"],
                        origin="builtin",
                        lifecycle="active",
                        manifest=manifest,
                        root_path=None,
                        content_sha256=digest,
                        expires_at=None,
                    )
                except DatabaseError:
                    # Read-only database mode: keep serving metadata from disk.
                    pass
            try:
                self.database.expire_stale_drafts()
            except DatabaseError:
                pass
            return [item[1] for item in bundled]

    def official_catalog(self) -> list[dict[str, Any]]:
        """List official heavy/optional plugins bundled for on-demand installation."""
        self.sync_builtins()
        installed = {item["plugin_key"].casefold(): item for item in self.database.list_plugins()}
        catalog: list[dict[str, Any]] = []
        for directory, manifest, digest in self._load_bundled_manifests(official_plugins_dir()):
            record = installed.get(manifest["key"].casefold())
            catalog.append(
                {
                    "plugin_key": manifest["key"],
                    "name": manifest["name"],
                    "version": manifest["version"],
                    "description": manifest["description"],
                    "tier": manifest["tier"],
                    "capabilities": manifest_capabilities(manifest),
                    "python_dependencies": list(manifest.get("python_dependencies", [])),
                    "source_path": str(directory),
                    "content_sha256": digest,
                    "installed": record is not None,
                    "installed_id": record["id"] if record else None,
                }
            )
        return catalog

    def install_official(self, plugin_key: str) -> dict[str, Any]:
        """Install one bundled official plugin into <SSM_DATA_DIR>/plugins/installed/."""
        self.sync_builtins()
        wanted = validate_plugin_key(plugin_key).casefold()
        match = next(
            (item for item in self._load_bundled_manifests(official_plugins_dir()) if item[1]["key"].casefold() == wanted),
            None,
        )
        if match is None:
            raise NotFoundError(f"official plugin not found in catalog: {plugin_key}")
        source_dir, manifest, _digest = match
        dest_dir = plugin_installed_dir() / manifest["key"]
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        shutil.copytree(source_dir, dest_dir, symlinks=False)
        ensure_private_dir(dest_dir)
        installed_manifest = load_manifest_file(dest_dir / "plugin.yaml")
        digest = compute_directory_sha256(dest_dir)
        record = self.database.upsert_plugin(
            plugin_key=installed_manifest["key"],
            name=installed_manifest["name"],
            version=installed_manifest["version"],
            tier=installed_manifest["tier"],
            origin="official",
            lifecycle="active",
            manifest=installed_manifest,
            root_path=str(dest_dir.resolve()),
            content_sha256=digest,
            expires_at=None,
        )
        return self._decorate(record, include_detail=True)

    # --- status & decoration -----------------------------------------------------

    def _inspect_record(self, record: dict[str, Any]) -> dict[str, Any]:
        manifest = record["manifest"]
        tier = record["tier"]
        lifecycle = record["lifecycle"]
        root_path = record.get("root_path")
        current_sha = record.get("content_sha256")
        status = "ready"
        status_message: str | None = None
        needs_approval = False

        if lifecycle == "disabled":
            status = "disabled"
            status_message = "Plugin is disabled."
        elif lifecycle == "expired":
            status = "expired"
            status_message = "Draft plugin has expired; promote it or prune expired drafts."
        elif root_path is not None:
            root = Path(root_path)
            if not root.is_dir() or not (root / "plugin.yaml").is_file():
                status = "missing"
                status_message = f"Plugin directory or plugin.yaml is missing: {root_path}"
            else:
                try:
                    current_sha = compute_directory_sha256(root)
                except ValidationError as exc:
                    status = "invalid"
                    status_message = str(exc)

        if status == "ready" and tier == "python_script":
            approved = record.get("approved_sha256")
            if not approved:
                status = "approval_required"
                needs_approval = True
                status_message = (
                    f"Tier B script plugin requires human approval before execution "
                    f"(run 'hoploom plugin approve {record['plugin_key']}')."
                )
            elif current_sha and not secrets.compare_digest(approved, current_sha):
                status = "hash_mismatch"
                needs_approval = True
                status_message = (
                    "Plugin files changed since last approval; review the changes and re-approve."
                )

        env_probe: dict[str, Any] | None = None
        deps = list(manifest.get("python_dependencies") or [])
        import_checks = list(manifest.get("import_checks") or [])
        if tier == "python_script" and deps:
            env_probe = self.envs.probe(record["plugin_key"], deps, import_checks)
            if status == "ready" and env_probe["status"] != "ready":
                status = "needs_attention"
                status_message = env_probe.get("message") or "Isolated plugin environment is not ready."

        return {
            "status": status,
            "status_message": status_message,
            "current_sha256": current_sha,
            "needs_approval": needs_approval,
            "env": env_probe,
        }

    def _decorate(self, record: dict[str, Any], *, include_detail: bool = False) -> dict[str, Any]:
        inspection = self._inspect_record(record)
        manifest = record["manifest"]
        operations = [
            {
                "id": op["id"],
                "title": op["title"],
                "description": op.get("description", ""),
                "capability": cap["kind"],
                "read_only": bool(op.get("read_only", True)),
                "mutating": bool(op.get("mutating", False)),
                "data_source_kind": op["data_source"]["kind"],
                "params_schema": op.get("params_schema", {}),
            }
            for cap in manifest.get("capabilities", [])
            for op in cap.get("operations", [])
        ]
        summary: dict[str, Any] = {
            "id": record["id"],
            "plugin_key": record["plugin_key"],
            "name": record["name"],
            "version": record["version"],
            "description": manifest.get("description", ""),
            "tier": record["tier"],
            "origin": record["origin"],
            "lifecycle": record["lifecycle"],
            "priority": manifest.get("priority", 50),
            "capabilities": manifest_capabilities(manifest),
            "operations": operations,
            "has_mutating": manifest_has_mutating(manifest),
            "root_path": record.get("root_path"),
            "content_sha256": inspection["current_sha256"],
            "approved_sha256": record.get("approved_sha256"),
            "needs_approval": inspection["needs_approval"],
            "status": inspection["status"],
            "status_message": inspection["status_message"],
            "python_dependencies": list(manifest.get("python_dependencies") or []),
            "env_status": inspection["env"]["status"] if inspection["env"] else "ready",
            "expires_at": record.get("expires_at"),
            "last_used_at": record.get("last_used_at"),
            "created_at": record["created_at"],
            "updated_at": record["updated_at"],
            "servers": [
                {"id": item["id"], "alias": item["alias"]}
                for item in record.get("servers", [])
            ],
        }
        if include_detail:
            summary["manifest"] = manifest
            summary["server_configs"] = {
                item["alias"]: item.get("config", {})
                for item in record.get("servers", [])
            }
            if record["tier"] == "python_script" and manifest.get("python_dependencies"):
                summary["env_plan"] = self.envs.plan(
                    record["plugin_key"],
                    manifest.get("python_dependencies", []),
                    manifest.get("import_checks", []),
                )
            else:
                summary["env_plan"] = None
        return summary

    # --- CRUD, listing & discovery -----------------------------------------------

    def list(
        self,
        *,
        server_identifier: str | None = None,
        origin: str | None = None,
        lifecycle: str | None = None,
        include_drafts: bool = True,
    ) -> list[dict[str, Any]]:
        self.sync_builtins()
        rows = self.database.list_plugins(server_identifier, origin=origin, lifecycle=lifecycle)
        result = [self._decorate(row) for row in rows]
        if not include_drafts:
            result = [item for item in result if item["origin"] != "draft"]
        return result

    def get(self, identifier: str) -> dict[str, Any]:
        self.sync_builtins()
        record = self.database.get_plugin(identifier)
        return self._decorate(record, include_detail=True)

    def discover(self, *, register: bool = True) -> dict[str, Any]:
        """Scan workspace, draft, and installed plugin directories with conflict detection."""
        self.sync_builtins()
        roots: list[tuple[str, str, Path]] = [
            ("workspace", "active", plugin_workspace_dir()),
            ("installed", "active", plugin_installed_dir()),
            ("draft", "draft", plugin_drafts_dir()),
        ]
        candidates: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        by_key: dict[str, list[dict[str, Any]]] = {}

        for folder_kind, default_lifecycle, root in roots:
            origin = "official" if folder_kind == "installed" else folder_kind
            if not root.is_dir():
                continue
            for entry in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
                if not entry.is_dir():
                    continue
                manifest_file = entry / "plugin.yaml"
                if not manifest_file.exists() and not manifest_file.is_symlink():
                    continue
                try:
                    manifest = load_manifest_file(manifest_file)
                    digest = compute_directory_sha256(entry)
                    item: dict[str, Any] = {
                        "plugin_key": manifest["key"],
                        "name": manifest["name"],
                        "version": manifest["version"],
                        "tier": manifest["tier"],
                        "origin": origin,
                        "lifecycle": default_lifecycle,
                        "path": str(entry.resolve()),
                        "content_sha256": digest,
                        "manifest": manifest,
                        "status": "available",
                    }
                    by_key.setdefault(manifest["key"].casefold(), []).append(item)
                except ValidationError as exc:
                    item = {
                        "plugin_key": None,
                        "origin": origin,
                        "path": str(entry),
                        "status": "invalid",
                        "error": str(exc),
                    }
                candidates.append(item)

        existing = {row["plugin_key"].casefold(): row for row in self.database.list_plugins()}
        for key_cf, group in by_key.items():
            if len(group) > 1:
                conflicts.append(
                    {
                        "type": "duplicate_key",
                        "plugin_key": group[0]["plugin_key"],
                        "paths": [c["path"] for c in group],
                    }
                )
                for c in group:
                    c["status"] = "conflict"
                continue
            candidate = group[0]
            current = existing.get(key_cf)
            if current is not None and current["origin"] == "builtin":
                conflicts.append(
                    {
                        "type": "shadows_builtin",
                        "plugin_key": candidate["plugin_key"],
                        "paths": [candidate["path"]],
                    }
                )
                candidate["status"] = "conflict"
                continue
            if current is not None and current.get("root_path"):
                if os.path.normcase(current["root_path"]) != os.path.normcase(candidate["path"]):
                    conflicts.append(
                        {
                            "type": "path_conflict",
                            "plugin_key": candidate["plugin_key"],
                            "paths": [current["root_path"], candidate["path"]],
                        }
                    )
                    candidate["status"] = "conflict"
                    continue
            if register and candidate["status"] == "available":
                expires = (
                    (datetime.now(timezone.utc) + timedelta(days=DEFAULT_DRAFT_TTL_DAYS)).isoformat(timespec="microseconds")
                    if candidate["origin"] == "draft"
                    else None
                )
                saved = self.database.upsert_plugin(
                    plugin_key=candidate["plugin_key"],
                    name=candidate["name"],
                    version=candidate["version"],
                    tier=candidate["tier"],
                    origin=candidate["origin"],
                    lifecycle=candidate["lifecycle"],
                    manifest=candidate["manifest"],
                    root_path=candidate["path"],
                    content_sha256=candidate["content_sha256"],
                    expires_at=expires,
                )
                candidate["status"] = "registered"
                candidate["registered_id"] = saved["id"]

        # Strip raw manifest blob from discovery summary to keep payload lean.
        public_candidates = [
            {k: v for k, v in item.items() if k != "manifest"} for item in candidates
        ]
        return {
            "ok": not conflicts,
            "candidates": public_candidates,
            "conflicts": conflicts,
            "official_catalog": self.official_catalog(),
        }

    # --- context resolution (purely local, zero network) -------------------------

    @staticmethod
    def _matches_host(cap: dict[str, Any], host: dict[str, Any]) -> list[str]:
        match = cap.get("match") or {}
        reasons: list[str] = []
        want_tags = set(match.get("host_tags") or [])
        host_tags = {t.casefold() for t in host.get("tags") or []}
        overlap = sorted(want_tags & host_tags)
        if overlap:
            reasons.append(f"tag:{','.join(overlap)}")
        want_os = set(match.get("os_families") or [])
        os_family = ((host.get("facts") or {}).get("os_family") or "").casefold()
        if want_os and os_family and os_family in want_os:
            reasons.append(f"os:{os_family}")
        return reasons

    @staticmethod
    def _matches_file(
        cap: dict[str, Any],
        filename: str,
        *,
        size_bytes: int | None = None,
        mime_type: str | None = None,
    ) -> tuple[bool, bool, str | None]:
        """Return ``(matched, is_fallback, reason)`` for one file.previewer capability."""
        match = cap.get("match") or {}
        base = posixpath.basename(filename)
        ext = posixpath.splitext(base)[1].casefold()
        extensions = set(match.get("extensions") or [])
        filenames = list(match.get("filenames") or [])
        mime_types = set(match.get("mime_types") or [])

        if ext and ext in extensions:
            return True, False, f"extension:{ext}"
        for pattern in filenames:
            if fnmatch.fnmatchcase(base, pattern) or fnmatch.fnmatchcase(base.casefold(), pattern.casefold()):
                return True, False, f"filename:{pattern}"
        if mime_type and mime_type.casefold() in mime_types:
            return True, False, f"mime:{mime_type.casefold()}"
        if match.get("fallback"):
            return True, True, "fallback"
        return False, False, None

    def resolve(
        self,
        *,
        server_identifiers: list[str] | None = None,
        filename: str | None = None,
        size_bytes: int | None = None,
        mime_type: str | None = None,
        capability: str | None = None,
    ) -> dict[str, Any]:
        """Resolve applicable plugins for hosts and/or a remote file, purely locally."""
        self.sync_builtins()
        all_rows = self.database.list_plugins()
        active_rows = [row for row in all_rows if row["lifecycle"] in {"active", "draft"}]
        decorated = {row["id"]: self._decorate(row) for row in active_rows}

        hosts_result: list[dict[str, Any]] = []
        if server_identifiers:
            seen_hosts: set[str] = set()
            for identifier in server_identifiers:
                host = self.database.get_server(identifier)
                if host["id"] in seen_hosts:
                    continue
                seen_hosts.add(host["id"])
                bound_ids = {row["id"] for row in self.database.list_plugins(host["id"])}
                bound_plugins: list[dict[str, Any]] = []
                recommended_plugins: list[dict[str, Any]] = []
                for row in active_rows:
                    if row["lifecycle"] == "expired":
                        continue
                    caps = row["manifest"].get("capabilities", [])
                    if capability and not any(c["kind"] == capability for c in caps):
                        continue
                    summary = decorated[row["id"]]
                    if row["id"] in bound_ids:
                        bound_plugins.append(summary)
                    else:
                        if row["origin"] == "draft":
                            continue
                        reasons: list[str] = []
                        for cap in caps:
                            if capability and cap["kind"] != capability:
                                continue
                            if cap["kind"] == "file.previewer":
                                continue
                            reasons.extend(self._matches_host(cap, host))
                        if reasons:
                            recommended_plugins.append({**summary, "match_reasons": sorted(set(reasons))})
                hosts_result.append(
                    {
                        "id": host["id"],
                        "alias": host["alias"],
                        "bound": bound_plugins,
                        "recommended": recommended_plugins,
                    }
                )

        file_matches: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        if filename:
            candidates: list[tuple[int, int, str, dict[str, Any]]] = []
            for row in active_rows:
                if row["lifecycle"] not in {"active", "draft"}:
                    continue
                for cap in row["manifest"].get("capabilities", []):
                    if cap["kind"] != "file.previewer":
                        continue
                    matched, is_fallback, reason = self._matches_file(
                        cap, filename, size_bytes=size_bytes, mime_type=mime_type
                    )
                    if not matched:
                        continue
                    cap_limit = (cap.get("match") or {}).get("max_bytes")
                    within_limit = True if (size_bytes is None or cap_limit is None) else (size_bytes <= cap_limit)
                    summary = decorated[row["id"]]
                    entry = {
                        **summary,
                        "match_reason": reason,
                        "is_fallback": is_fallback,
                        "within_limit": within_limit,
                        "max_bytes": cap_limit,
                    }
                    # Prefer ready non-fallback higher-priority plugins.
                    ready_rank = 0 if summary["status"] == "ready" else 1
                    fallback_rank = 1 if is_fallback else 0
                    priority = int(row["manifest"].get("priority", 50))
                    candidates.append((fallback_rank, ready_rank, -priority, entry))
            candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]["plugin_key"]))
            file_matches = [item[3] for item in candidates]
            # Flag same-priority non-fallback conflicts among active ready previewers.
            non_fallback = [m for m in file_matches if not m["is_fallback"] and m["origin"] != "draft"]
            if len(non_fallback) >= 2 and non_fallback[0]["priority"] == non_fallback[1]["priority"]:
                top_prio = non_fallback[0]["priority"]
                tied = [m["plugin_key"] for m in non_fallback if m["priority"] == top_prio]
                conflicts.append(
                    {
                        "type": "preview_priority_tie",
                        "filename": posixpath.basename(filename),
                        "priority": top_prio,
                        "plugins": tied,
                    }
                )

        return {
            "ok": True,
            "hosts": hosts_result,
            "file_matches": file_matches,
            "conflicts": conflicts,
        }

    # --- host bindings -----------------------------------------------------------

    def attach(
        self, plugin_identifier: str, server_identifiers: list[str], *, config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.sync_builtins()
        record = self.database.attach_plugin(plugin_identifier, server_identifiers, config=config)
        return self._decorate(record, include_detail=True)

    def detach(self, plugin_identifier: str, server_identifiers: list[str]) -> dict[str, Any]:
        self.sync_builtins()
        record = self.database.detach_plugin(plugin_identifier, server_identifiers)
        return self._decorate(record, include_detail=True)

    def set_plugin_servers(self, plugin_identifier: str, server_identifiers: list[str]) -> dict[str, Any]:
        self.sync_builtins()
        record = self.database.set_plugin_servers(plugin_identifier, server_identifiers)
        return self._decorate(record, include_detail=True)

    def set_server_plugins(
        self,
        server_identifier: str,
        plugin_identifiers: list[str],
        *,
        configs: dict[str, dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        self.sync_builtins()
        rows = self.database.set_server_plugins(server_identifier, plugin_identifiers, configs=configs)
        return [self._decorate(row) for row in rows]

    # --- drafting, verifying, approving, promoting, pruning ----------------------

    def draft(
        self,
        *,
        key: str,
        name: str | None = None,
        description: str | None = None,
        tier: str = "declarative",
        capability: str = "host.service",
        operation_id: str = "status",
        operation_title: str = "Status",
        argv: list[str] | None = None,
        parser: str = "raw_text",
        delimiter: str = "|",
        columns: list[str] | None = None,
        extensions: list[str] | None = None,
        manifest_yaml: str | None = None,
        script_code: str | None = None,
        python_dependencies: list[str] | None = None,
        ttl_days: int = DEFAULT_DRAFT_TTL_DAYS,
    ) -> dict[str, Any]:
        """Scaffold a new draft plugin under <SSM_DATA_DIR>/plugins/drafts/<key>/."""
        self.sync_builtins()
        plugin_key = validate_plugin_key(key)
        if not 1 <= ttl_days <= MAX_DRAFT_TTL_DAYS:
            raise ValidationError(f"draft TTL must be between 1 and {MAX_DRAFT_TTL_DAYS} days")
        try:
            self.database.get_plugin(plugin_key)
        except NotFoundError:
            pass
        else:
            raise ConflictError(f"plugin already exists: {plugin_key}; never overwrite an existing plugin silently")

        draft_dir = plugin_drafts_dir() / plugin_key
        if draft_dir.exists():
            raise ConflictError(f"draft directory already exists: {draft_dir}")

        if manifest_yaml is not None:
            parsed = parse_manifest_text(manifest_yaml)
            if parsed["key"].casefold() != plugin_key.casefold():
                raise ValidationError(
                    f"manifest key {parsed['key']!r} does not match requested draft key {plugin_key!r}"
                )
            manifest_text = manifest_yaml
            tier = parsed["tier"]
        else:
            op_id = validate_plugin_operation_id(operation_id)
            doc: dict[str, Any] = {
                "api_version": "hoploom.plugin/v1",
                "key": plugin_key,
                "name": name or plugin_key.split(".", 1)[1].replace("-", " ").title(),
                "version": "0.1.0",
                "description": description or f"Draft plugin for {plugin_key}",
                "tier": tier,
            }
            if tier == "python_script":
                doc["entrypoint"] = "main.py"
                if python_dependencies:
                    doc["python_dependencies"] = list(python_dependencies)

            cap_match: dict[str, Any] = {}
            if capability == "file.previewer":
                cap_match["extensions"] = extensions or [".dat"]
                data_source: dict[str, Any] = {"kind": "file_stage" if tier == "python_script" else "file_slice", "max_bytes": 262_144}
            else:
                data_source = {
                    "kind": "ssh_exec",
                    "argv": argv or ["uname", "-a"],
                    "timeout_seconds": 15,
                    "max_output_bytes": 262_144,
                }

            operation: dict[str, Any] = {
                "id": op_id,
                "title": operation_title,
                "read_only": True,
                "data_source": data_source,
            }
            if tier == "declarative":
                transform: dict[str, Any] = {"parser": parser}
                if parser == "delimited_text":
                    transform["delimiter"] = delimiter
                    transform["columns"] = columns or ["Value"]
                    transform["view"] = {"kind": "table", "title": operation_title}
                else:
                    transform["view"] = {"kind": "code", "title": operation_title}
                operation["transform"] = transform

            doc["capabilities"] = [{"kind": capability, "match": cap_match, "operations": [operation]}]
            manifest_text = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)

        ensure_private_dir(draft_dir)
        try:
            (draft_dir / "plugin.yaml").write_text(manifest_text, encoding="utf-8")
            if tier == "python_script":
                code = script_code or (
                    'import json, sys\n\n'
                    'def main():\n'
                    '    payload = json.loads(sys.stdin.read() or "{}")\n'
                    '    print(json.dumps({\n'
                    '        "ok": True,\n'
                    '        "summary": "Draft script output",\n'
                    '        "blocks": [{"kind": "notice", "tone": "info", "message": f"Operation: {payload.get(\'operation\')}"}],\n'
                    '    }))\n\n'
                    'if __name__ == "__main__":\n'
                    '    main()\n'
                )
                (draft_dir / "main.py").write_text(code, encoding="utf-8")
            manifest = load_manifest_file(draft_dir / "plugin.yaml")
            digest = compute_directory_sha256(draft_dir)
        except Exception:
            shutil.rmtree(draft_dir, ignore_errors=True)
            raise

        expires_at = (datetime.now(timezone.utc) + timedelta(days=ttl_days)).isoformat(timespec="microseconds")
        record = self.database.create_plugin(
            plugin_key=manifest["key"],
            name=manifest["name"],
            version=manifest["version"],
            tier=manifest["tier"],
            origin="draft",
            lifecycle="draft",
            manifest=manifest,
            root_path=str(draft_dir.resolve()),
            content_sha256=digest,
            approved_sha256=None,
            expires_at=expires_at,
        )
        return self._decorate(record, include_detail=True)

    def verify(self, identifier: str) -> dict[str, Any]:
        """Run manifest, capability ceiling, hash, AST, and env verification."""
        self.sync_builtins()
        record = self.database.get_plugin(identifier)
        checks: list[dict[str, Any]] = []
        warnings: list[str] = []
        manifest = record["manifest"]
        current_sha = record.get("content_sha256")
        ok = True

        if record.get("root_path"):
            root = Path(record["root_path"])
            try:
                manifest = load_manifest_file(root / "plugin.yaml")
                checks.append({"id": "manifest", "status": "ok", "message": "plugin.yaml passed schema and capability ceiling checks."})
            except ValidationError as exc:
                ok = False
                checks.append({"id": "manifest", "status": "failed", "message": str(exc)})
            try:
                current_sha = compute_directory_sha256(root)
                checks.append({"id": "integrity", "status": "ok", "message": f"Tree SHA-256: {current_sha}"})
            except ValidationError as exc:
                ok = False
                checks.append({"id": "integrity", "status": "failed", "message": str(exc)})
            if ok and manifest["tier"] == "python_script" and manifest.get("entrypoint"):
                entry_path = root / manifest["entrypoint"]
                try:
                    source = entry_path.read_text(encoding="utf-8")
                    tree = ast.parse(source, filename=str(entry_path))
                    checks.append({"id": "syntax", "status": "ok", "message": f"{manifest['entrypoint']} parsed cleanly."})
                    found_risky: set[str] = set()
                    for node in ast.walk(tree):
                        if isinstance(node, ast.Import):
                            for alias in node.names:
                                top = alias.name.split(".", 1)[0]
                                if top in _RISKY_AST_MODULES:
                                    found_risky.add(top)
                        elif isinstance(node, ast.ImportFrom) and node.module:
                            top = node.module.split(".", 1)[0]
                            if top in _RISKY_AST_MODULES:
                                found_risky.add(top)
                    if found_risky:
                        msg = (
                            f"Script imports sensitive modules ({', '.join(sorted(found_risky))}); "
                            "inspect source code carefully before approving."
                        )
                        warnings.append(msg)
                        checks.append({"id": "static_review", "status": "warning", "message": msg})
                except (OSError, SyntaxError, UnicodeDecodeError) as exc:
                    ok = False
                    checks.append({"id": "syntax", "status": "failed", "message": f"Entrypoint error: {exc}"})
            if ok:
                # Sync refreshed manifest & content hash without touching approved_sha256.
                record = self.database.update_plugin_state(
                    record["id"],
                    content_sha256=current_sha,
                    manifest=manifest,
                )
        else:
            checks.append({"id": "manifest", "status": "ok", "message": "Bundled builtin plugin manifest verified."})

        if manifest["tier"] == "python_script":
            approved = record.get("approved_sha256")
            if not approved:
                checks.append(
                    {
                        "id": "approval",
                        "status": "warning",
                        "message": f"Not yet approved. Run 'hoploom plugin approve {record['plugin_key']}' after reviewing.",
                    }
                )
            elif current_sha and not secrets.compare_digest(approved, current_sha):
                checks.append(
                    {
                        "id": "approval",
                        "status": "warning",
                        "message": "Approved hash differs from current files; re-approval is required.",
                    }
                )
            else:
                checks.append({"id": "approval", "status": "ok", "message": f"Approved SHA-256 matches ({approved[:12]})."})

            deps = manifest.get("python_dependencies") or []
            if deps:
                env_probe = self.envs.probe(record["plugin_key"], deps, manifest.get("import_checks") or [])
                checks.append(
                    {
                        "id": "environment",
                        "status": "ok" if env_probe["status"] == "ready" else "warning",
                        "message": "Isolated plugin virtualenv is ready."
                        if env_probe["status"] == "ready"
                        else f"Environment status: {env_probe['status']}; run 'hoploom plugin deps-install {record['plugin_key']}'.",
                    }
                )

        return {
            "ok": ok,
            "plugin": self._decorate(record, include_detail=True),
            "content_sha256": current_sha,
            "checks": checks,
            "warnings": warnings,
        }

    def approve(
        self,
        identifier: str,
        *,
        expected_sha256: str | None = None,
        actor: str = "cli",
    ) -> dict[str, Any]:
        """Record explicit human approval for the current plugin directory SHA-256."""
        self.sync_builtins()
        verification = self.verify(identifier)
        if not verification["ok"]:
            raise ValidationError("cannot approve a plugin that fails verification")
        record = self.database.get_plugin(identifier)
        current_sha = verification["content_sha256"]
        if not current_sha:
            raise ValidationError("plugin has no verifiable content digest")
        if expected_sha256 is not None and not secrets.compare_digest(expected_sha256.strip().lower(), current_sha.lower()):
            raise ConflictError(
                f"plugin content changed before approval (expected {expected_sha256[:12]}, found {current_sha[:12]})"
            )
        updated = self.database.approve_plugin(
            record["id"],
            approved_sha256=current_sha,
            content_sha256=current_sha,
            manifest=verification["plugin"]["manifest"],
        )
        audit.record(
            "plugin_approve",
            actor=actor,
            plugin_key=updated["plugin_key"],
            approved_sha256=current_sha,
        )
        return self._decorate(updated, include_detail=True)

    def promote(self, identifier: str, *, actor: str = "cli") -> dict[str, Any]:
        """Promote a verified draft plugin into <SSM_DATA_DIR>/plugins/workspace/<key>/."""
        self.sync_builtins()
        verification = self.verify(identifier)
        if not verification["ok"]:
            raise ValidationError("draft plugin must pass verification before promotion")
        record = self.database.get_plugin(identifier)
        if record["origin"] != "draft":
            raise ValidationError(f"plugin {record['plugin_key']!r} is already {record['origin']}, not a draft")
        src_root = Path(record["root_path"])
        dest_root = plugin_workspace_dir() / record["plugin_key"]
        if dest_root.exists():
            raise ConflictError(f"workspace plugin directory already exists: {dest_root}")
        shutil.move(str(src_root), str(dest_root))
        ensure_private_dir(dest_root)
        new_sha = compute_directory_sha256(dest_root)
        keep_approved = (
            record["approved_sha256"]
            if record.get("approved_sha256") and secrets.compare_digest(record["approved_sha256"], new_sha)
            else None
        )
        updated = self.database.update_plugin_state(
            record["id"],
            origin="workspace",
            lifecycle="active",
            root_path=str(dest_root.resolve()),
            clear_expires_at=True,
            content_sha256=new_sha,
            approved_sha256=keep_approved,
            clear_approved_sha256=keep_approved is None,
        )
        audit.record(
            "plugin_promote",
            actor=actor,
            plugin_key=updated["plugin_key"],
            from_origin="draft",
        )
        return self._decorate(updated, include_detail=True)

    def prune_drafts(self, *, include_all: bool = False) -> dict[str, Any]:
        self.sync_builtins()
        pruned = self.database.prune_drafts(include_all=include_all)
        drafts_base = plugin_drafts_dir().resolve()
        removed_paths: list[str] = []
        for item in pruned:
            raw_root = item.get("root_path")
            if not raw_root:
                continue
            target = Path(raw_root).resolve(strict=False)
            try:
                target.relative_to(drafts_base)
            except ValueError:
                continue
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
                removed_paths.append(str(target))
        return {
            "ok": True,
            "pruned_count": len(pruned),
            "pruned_keys": [item["plugin_key"] for item in pruned],
            "removed_paths": removed_paths,
        }

    def set_enabled(self, identifier: str, enabled: bool) -> dict[str, Any]:
        self.sync_builtins()
        record = self.database.get_plugin(identifier)
        if record["lifecycle"] == "expired" and enabled:
            raise ValidationError("expired draft cannot be enabled directly; promote it first")
        target = ("draft" if record["origin"] == "draft" else "active") if enabled else "disabled"
        updated = self.database.update_plugin_state(record["id"], lifecycle=target)
        return self._decorate(updated, include_detail=True)

    def remove(self, identifier: str, *, delete_files: bool = False) -> dict[str, Any]:
        self.sync_builtins()
        record = self.database.get_plugin(identifier)
        if record["origin"] == "builtin":
            raise ValidationError("builtin plugins cannot be removed; disable them instead")
        removed = self.database.delete_plugin(record["id"])
        if delete_files and removed.get("root_path"):
            base = plugins_dir().resolve()
            target = Path(removed["root_path"]).resolve(strict=False)
            try:
                target.relative_to(base)
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
            except ValueError:
                pass
        return self._decorate(removed)

    def deps_plan(self, identifier: str) -> dict[str, Any]:
        self.sync_builtins()
        record = self.database.get_plugin(identifier)
        manifest = record["manifest"]
        return self.envs.plan(
            record["plugin_key"],
            manifest.get("python_dependencies") or [],
            manifest.get("import_checks") or [],
        )

    def deps_install(self, identifier: str, *, timeout: int = 300) -> dict[str, Any]:
        self.sync_builtins()
        record = self.database.get_plugin(identifier)
        manifest = record["manifest"]
        return self.envs.prepare(
            record["plugin_key"],
            manifest.get("python_dependencies") or [],
            manifest.get("import_checks") or [],
            timeout=timeout,
        )

    # --- execution: host services & file preview ---------------------------------

    def _require_runnable(
        self,
        record: dict[str, Any],
        operation: dict[str, Any],
        *,
        allow_mutating: bool,
    ) -> None:
        if record["lifecycle"] == "disabled":
            raise PluginError(
                f"plugin {record['plugin_key']!r} is disabled",
                error_code="plugin_disabled",
                status_code=409,
            )
        if record["lifecycle"] == "expired":
            raise PluginError(
                f"draft plugin {record['plugin_key']!r} has expired; promote or recreate it",
                error_code="plugin_expired",
                status_code=409,
            )
        if operation.get("mutating") and not allow_mutating:
            raise PluginApprovalError(
                f"operation {operation['id']!r} on plugin {record['plugin_key']!r} is mutating and requires explicit confirmation",
                error_code="mutating_confirmation_required",
            )
        if record["tier"] == "python_script":
            root = record.get("root_path")
            if not root or not Path(root).is_dir():
                raise PluginApprovalError(
                    f"plugin {record['plugin_key']!r} directory is missing",
                    error_code="hash_mismatch",
                )
            approved = record.get("approved_sha256")
            if not approved:
                raise PluginApprovalError(
                    f"plugin {record['plugin_key']!r} requires human approval before execution; "
                    f"run 'hoploom plugin approve {record['plugin_key']}' after reviewing its code",
                    error_code="approval_required",
                )
            current_sha = compute_directory_sha256(Path(root))
            if not secrets.compare_digest(current_sha, approved):
                raise PluginApprovalError(
                    f"plugin {record['plugin_key']!r} files changed since approval; review and re-approve before running",
                    error_code="hash_mismatch",
                )

    def _make_stage(self) -> Path:
        return plugin_stage_dir(uuid.uuid4().hex)

    def invoke(
        self,
        host_identifier: str,
        plugin_identifier: str,
        *,
        operation_id: str | None = None,
        params: Mapping[str, Any] | None = None,
        actor: str = "cli",
        cancel: threading.Event | None = None,
        allow_mutating: bool = False,
    ) -> dict[str, Any]:
        """Run one host plugin operation through the Fetch-Transform pipeline."""
        self.sync_builtins()
        host = self.database.get_server(host_identifier)
        record = self.database.get_plugin(plugin_identifier)
        manifest = record["manifest"]
        capability, operation = find_operation(manifest, operation_id)
        if capability["kind"] == "file.previewer":
            raise ValidationError(
                f"plugin {record['plugin_key']!r} is a file previewer; call preview_file / 'hoploom preview' with a remote file path"
            )
        self._require_runnable(record, operation, allow_mutating=allow_mutating)
        resolved_params = validate_operation_params(operation, params)
        host_config = self.database.get_server_plugin_config(host["id"], record["id"])

        audit.record(
            "plugin_invoke",
            actor=actor,
            plugin_key=record["plugin_key"],
            operation=operation["id"],
            tier=record["tier"],
            origin=record["origin"],
            alias=host["alias"],
        )
        start = time.monotonic()
        stage_dir: Path | None = None
        try:
            data_source = operation["data_source"]
            kind = data_source["kind"]
            fetched: dict[str, Any] = {
                "host_alias": host["alias"],
                "params": resolved_params,
                "config": host_config,
            }
            if kind == "local_metadata":
                from . import tunnels

                fetched["host"] = {
                    "alias": host["alias"],
                    "hostname": host["hostname"],
                    "port": host["port"],
                    "username": host["username"],
                    "tags": host.get("tags", []),
                    "facts": host.get("facts"),
                }
                fetched["tunnels"] = tunnels.summarize(self.database, server_identifier=host["id"])
            elif kind == "ssh_exec":
                argv = render_argv(data_source["argv"], resolved_params)
                timeout_s = int(data_source.get("timeout_seconds", 15))
                max_out = int(data_source.get("max_output_bytes", 262_144))
                result = self.runner().execute(
                    host["id"],
                    argv,
                    timeout=timeout_s,
                    capture=True,
                )
                stdout = str(result.get("stdout") or "")
                stderr = str(result.get("stderr") or "")
                encoded = stdout.encode("utf-8", "replace")
                truncated = len(encoded) > max_out
                if truncated:
                    stdout = encoded[:max_out].decode("utf-8", "ignore")
                if not result.get("ok"):
                    error_code = str(result.get("error_code") or "ssh_failed")
                    detail = stderr.strip()[:300] or f"remote command exited with status {result.get('returncode')}"
                    raise PluginExecutionError(detail, error_code=error_code, status_code=502)
                fetched["text"] = stdout
                fetched["stderr"] = stderr[:4096]
                fetched["returncode"] = result.get("returncode", 0)
                fetched["truncated"] = truncated
            else:
                raise ValidationError(f"data_source kind {kind!r} requires a remote file path")

            if record["tier"] == "declarative":
                transformed = run_declarative_transform(operation, fetched)
            else:
                python_exe = self.envs.require_ready_python(
                    record["plugin_key"],
                    manifest.get("python_dependencies") or [],
                    manifest.get("import_checks") or [],
                )
                stage_dir = self._make_stage()
                script_payload = {
                    "api_version": "hoploom.plugin/v1",
                    "plugin_key": record["plugin_key"],
                    "operation": operation["id"],
                    "host": {"alias": host["alias"], "tags": host.get("tags", []), "facts": host.get("facts")},
                    "params": resolved_params,
                    "config": host_config,
                    "data": {
                        "text": fetched.get("text"),
                        "truncated": bool(fetched.get("truncated", False)),
                        "tunnels": fetched.get("tunnels"),
                    },
                }
                transformed = run_python_script_plugin(
                    plugin_record=record,
                    manifest=manifest,
                    python_executable=python_exe,
                    payload=script_payload,
                    work_dir=stage_dir,
                    timeout_seconds=int(data_source.get("timeout_seconds", 20)),
                    cancel=cancel,
                )

            latency_ms = round((time.monotonic() - start) * 1000)
            self.database.touch_plugin_used(record["id"])
            audit.record(
                "plugin_invoke_result",
                actor=actor,
                plugin_key=record["plugin_key"],
                operation=operation["id"],
                tier=record["tier"],
                origin=record["origin"],
                alias=host["alias"],
                ok=True,
                latency_ms=latency_ms,
            )
            return {
                "ok": True,
                "plugin_key": record["plugin_key"],
                "plugin_name": record["name"],
                "operation": operation["id"],
                "tier": record["tier"],
                "origin": record["origin"],
                "alias": host["alias"],
                "remote_path": None,
                "summary": transformed.get("summary", ""),
                "truncated": bool(transformed.get("truncated", False)),
                "latency_ms": latency_ms,
                "blocks": transformed["blocks"],
            }
        except (PluginError, SSHError, ValidationError) as exc:
            latency_ms = round((time.monotonic() - start) * 1000)
            err_code = getattr(exc, "error_code", exc.__class__.__name__)
            audit.record(
                "plugin_invoke_result",
                actor=actor,
                plugin_key=record["plugin_key"],
                operation=operation["id"],
                tier=record["tier"],
                origin=record["origin"],
                alias=host["alias"],
                ok=False,
                error_code=str(err_code),
                latency_ms=latency_ms,
            )
            raise
        finally:
            if stage_dir is not None:
                remove_tree_best_effort(stage_dir)

    def preview_file(
        self,
        host_identifier: str,
        remote_path: str,
        *,
        plugin_identifier: str | None = None,
        operation_id: str | None = None,
        offset: int | None = None,
        max_bytes: int | None = None,
        actor: str = "cli",
        cancel: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Preview one remote file safely through the Fetch-Transform pipeline."""
        self.sync_builtins()
        host = self.database.get_server(host_identifier)
        clean_path = validate_web_file_path(remote_path)
        filename = posixpath.basename(clean_path)

        if plugin_identifier is not None:
            record = self.database.get_plugin(plugin_identifier)
        else:
            resolution = self.resolve(filename=filename)
            ready = [m for m in resolution["file_matches"] if m["status"] == "ready"]
            chosen = ready[0] if ready else (resolution["file_matches"][0] if resolution["file_matches"] else None)
            if chosen is None:
                raise PluginUnsupportedError(
                    f"no file preview plugin matched {filename!r}",
                    error_code="unsupported",
                    status_code=422,
                )
            record = self.database.get_plugin(chosen["id"])

        manifest = record["manifest"]
        capability, operation = find_operation(manifest, operation_id)
        if capability["kind"] != "file.previewer":
            raise ValidationError(f"plugin {record['plugin_key']!r} is not a file.previewer")
        self._require_runnable(record, operation, allow_mutating=False)

        data_source = operation["data_source"]
        ds_kind = data_source["kind"]
        cap_max = (capability.get("match") or {}).get("max_bytes")
        ds_max = int(data_source.get("max_bytes") or DEFAULT_PREVIEW_MAX_BYTES)
        effective_max = ds_max
        if max_bytes is not None:
            if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes < 1:
                raise ValidationError("max_bytes must be a positive integer")
            slice_ceiling = min(cap_max or ds_max, 512 * 1024) if ds_kind == "file_slice" else ds_max
            effective_max = min(max(ds_max, slice_ceiling), max_bytes)
        if offset is not None and (not isinstance(offset, int) or isinstance(offset, bool) or offset < 0):
            raise ValidationError("offset must be a non-negative integer")

        audit.record(
            "plugin_invoke",
            actor=actor,
            plugin_key=record["plugin_key"],
            operation=operation["id"],
            tier=record["tier"],
            origin=record["origin"],
            alias=host["alias"],
            path=clean_path,
        )
        start = time.monotonic()
        stage_dir: Path | None = None
        try:
            runner = self.runner()
            fetched: dict[str, Any] = {
                "host_alias": host["alias"],
                "remote_path": clean_path,
                "filename": filename,
            }
            if ds_kind == "file_slice":
                mode = "range" if offset is not None else data_source.get("mode", "head")
                slice_offset = int(offset) if offset is not None else int(data_source.get("offset", 0))
                slice_res = runner.read_file_slice(
                    host["id"],
                    clean_path,
                    mode=mode,
                    offset=slice_offset,
                    max_bytes=effective_max,
                    stage_limit=cap_max or DEFAULT_PREVIEW_MAX_BYTES,
                    fallback_stage=bool(data_source.get("fallback_stage", True)),
                    timeout=int(data_source.get("timeout_seconds", 20)),
                    cancel=cancel,
                )
                fetched["raw_bytes"] = slice_res["data"]
                fetched["offset"] = int(slice_res.get("offset", 0))
                fetched["read_bytes"] = len(slice_res["data"])
                fetched["truncated"] = bool(slice_res.get("truncated", False))
                fetched["file_meta"] = slice_res.get("metadata")
                fetched["channel"] = slice_res.get("channel")
                if slice_res.get("notice"):
                    fetched["notice"] = slice_res["notice"]
            elif ds_kind == "file_stage":
                stage_dir = self._make_stage()
                staged = runner.stage_readonly_file(
                    host["id"],
                    clean_path,
                    stage_dir,
                    max_bytes=min(effective_max, cap_max) if cap_max else effective_max,
                    timeout=int(data_source.get("timeout_seconds", 30)),
                    cancel=cancel,
                )
                fetched["staged_path"] = staged["local_path"]
                fetched["offset"] = 0
                fetched["read_bytes"] = int(staged.get("bytes") or 0)
                fetched["file_meta"] = staged.get("metadata")
                fetched["channel"] = "sftp_stage"
                fetched["truncated"] = False
            else:
                raise ValidationError(f"file.previewer cannot use data_source {ds_kind!r}")

            if record["tier"] == "declarative":
                transformed = run_declarative_transform(operation, fetched)
            else:
                python_exe = self.envs.require_ready_python(
                    record["plugin_key"],
                    manifest.get("python_dependencies") or [],
                    manifest.get("import_checks") or [],
                )
                if stage_dir is None:
                    stage_dir = self._make_stage()
                staged_file = fetched.get("staged_path")
                if staged_file is None and fetched.get("raw_bytes") is not None:
                    # Write bounded slice read-only inside stage_dir so Tier B scripts always get a file path.
                    slice_path = stage_dir / filename
                    slice_path.write_bytes(fetched["raw_bytes"])
                    if os.name != "nt":
                        slice_path.chmod(0o400)
                    staged_file = str(slice_path)
                script_payload = {
                    "api_version": "hoploom.plugin/v1",
                    "plugin_key": record["plugin_key"],
                    "operation": operation["id"],
                    "file": {
                        "remote_path": clean_path,
                        "filename": filename,
                        "staged_path": staged_file,
                        "metadata": fetched.get("file_meta"),
                        "truncated": bool(fetched.get("truncated", False)),
                        "channel": fetched.get("channel"),
                    },
                }
                transformed = run_python_script_plugin(
                    plugin_record=record,
                    manifest=manifest,
                    python_executable=python_exe,
                    payload=script_payload,
                    work_dir=stage_dir,
                    timeout_seconds=int(data_source.get("timeout_seconds", 30)),
                    cancel=cancel,
                )

            latency_ms = round((time.monotonic() - start) * 1000)
            self.database.touch_plugin_used(record["id"])
            audit.record(
                "plugin_invoke_result",
                actor=actor,
                plugin_key=record["plugin_key"],
                operation=operation["id"],
                tier=record["tier"],
                origin=record["origin"],
                alias=host["alias"],
                path=clean_path,
                ok=True,
                latency_ms=latency_ms,
            )
            file_meta = fetched.get("file_meta")
            total_bytes = int(file_meta["size"]) if isinstance(file_meta, dict) and file_meta.get("size") is not None else None
            return {
                "ok": True,
                "plugin_key": record["plugin_key"],
                "plugin_name": record["name"],
                "operation": operation["id"],
                "tier": record["tier"],
                "origin": record["origin"],
                "alias": host["alias"],
                "remote_path": clean_path,
                "summary": transformed.get("summary", ""),
                "truncated": bool(transformed.get("truncated", False)),
                "latency_ms": latency_ms,
                "offset": int(fetched.get("offset", 0)),
                "read_bytes": fetched.get("read_bytes"),
                "total_bytes": total_bytes,
                "channel": fetched.get("channel"),
                "blocks": transformed["blocks"],
            }
        except FileOperationError as exc:
            latency_ms = round((time.monotonic() - start) * 1000)
            audit.record(
                "plugin_invoke_result",
                actor=actor,
                plugin_key=record["plugin_key"],
                operation=operation["id"],
                tier=record["tier"],
                origin=record["origin"],
                alias=host["alias"],
                path=clean_path,
                ok=False,
                error_code=exc.error_code,
                latency_ms=latency_ms,
            )
            if exc.error_code == "too_large":
                raise PluginTooLargeError(str(exc), error_code="too_large") from exc
            if exc.error_code == "range_unsupported_on_sftp_only_host":
                raise PluginUnsupportedError(str(exc), error_code=exc.error_code, status_code=422) from exc
            raise
        except (PluginError, SSHError, ValidationError) as exc:
            latency_ms = round((time.monotonic() - start) * 1000)
            err_code = getattr(exc, "error_code", exc.__class__.__name__)
            audit.record(
                "plugin_invoke_result",
                actor=actor,
                plugin_key=record["plugin_key"],
                operation=operation["id"],
                tier=record["tier"],
                origin=record["origin"],
                alias=host["alias"],
                path=clean_path,
                ok=False,
                error_code=str(err_code),
                latency_ms=latency_ms,
            )
            raise
        finally:
            if stage_dir is not None:
                remove_tree_best_effort(stage_dir)

    # --- doctor health summary ---------------------------------------------------

    def health_summary(self) -> dict[str, Any]:
        """Advisory plugin health summary for ``hoploom doctor`` (never fails core ok)."""
        items = self.list(include_drafts=True)
        pending_approval = [p["plugin_key"] for p in items if p["status"] in {"approval_required", "hash_mismatch"}]
        needs_env = [p["plugin_key"] for p in items if p["status"] == "needs_attention"]
        expired = [p["plugin_key"] for p in items if p["status"] == "expired"]
        missing = [p["plugin_key"] for p in items if p["status"] in {"missing", "invalid"}]
        issues = bool(pending_approval or needs_env or expired or missing)
        message = None
        if pending_approval:
            message = f"{len(pending_approval)} plugin(s) await approval ({', '.join(pending_approval[:3])})"
        elif needs_env:
            message = f"{len(needs_env)} plugin(s) need isolated environment setup ({', '.join(needs_env[:3])})"
        elif expired:
            message = f"{len(expired)} expired draft plugin(s) can be pruned with 'hoploom plugin prune-drafts'"
        elif missing:
            message = f"{len(missing)} plugin(s) have missing or invalid local files"
        return {
            "ok": not issues,
            "required": False,
            "total": len(items),
            "builtin": sum(1 for p in items if p["origin"] == "builtin"),
            "official": sum(1 for p in items if p["origin"] == "official"),
            "workspace": sum(1 for p in items if p["origin"] == "workspace"),
            "drafts": sum(1 for p in items if p["origin"] == "draft"),
            "pending_approval": pending_approval,
            "needs_env": needs_env,
            "expired_drafts": expired,
            "message": message,
        }
