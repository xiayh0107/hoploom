"""Bounded plugin.yaml manifest parser, schema validator, and directory hashing.

Every plugin—builtin, official, workspace, or draft—declares its identity,
security tier, matching hints, data sources, and operations in ``plugin.yaml``.
Parsing fails closed on oversized files, YAML anchors/aliases, unknown fields,
path traversal, symlinks, or capability-ceiling violations (for example, a
``file.previewer`` attempting to declare ``ssh_exec`` or mutating operations).
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any

import yaml

from .validation import (
    CONTROL_RE,
    MAX_PLUGIN_PREVIEW_BYTES,
    NOTE_CONTROL_RE,
    ValidationError,
    validate_plugin_glob,
    validate_plugin_key,
    validate_plugin_max_bytes,
    validate_plugin_operation_id,
    validate_plugin_version,
)


PLUGIN_API_VERSION = "hoploom.plugin/v1"
MAX_MANIFEST_BYTES = 64 * 1024
MAX_MANIFEST_YAML_DEPTH = 32
MAX_PLUGIN_TREE_FILES = 256
MAX_PLUGIN_TREE_BYTES = 4 * 1024 * 1024

PLUGIN_TIERS = ("declarative", "python_script")
PLUGIN_ORIGINS = ("builtin", "official", "workspace", "draft")
PLUGIN_LIFECYCLES = ("active", "draft", "disabled", "expired")
CAPABILITY_KINDS = ("file.previewer", "host.service", "host.probe", "workflow.action")
DATA_SOURCE_KINDS = ("file_slice", "file_stage", "ssh_exec", "local_metadata")
FILE_SLICE_MODES = ("head", "tail", "range")
TRANSFORM_PARSERS = (
    "json",
    "delimited_text",
    "regex_table",
    "lines",
    "raw_text",
    "media_bytes",
    "tunnel_hint",
)
VIEW_KINDS = (
    "metrics",
    "key_value",
    "table",
    "code",
    "markdown",
    "media",
    "tunnel_hint",
    "notice",
)
PARAM_TYPES = ("string", "integer", "boolean")

_PEP508_SAFE_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}(?:\[[A-Za-z0-9_,.-]+\])?(?:\s*(?:==|!=|>=|<=|>|<|~=)\s*[A-Za-z0-9.*+_!-]+(?:\s*,\s*(?:==|!=|>=|<=|>|<|~=)\s*[A-Za-z0-9.*+_!-]+)*)?$"
)
_IMPORT_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
_EXTENSION_RE = re.compile(r"^\.[A-Za-z0-9][A-Za-z0-9._-]{0,30}$")
_MIME_RE = re.compile(r"^[a-z0-9][a-z0-9.+-]*/[a-z0-9][a-z0-9.+-]*$")
_PLACEHOLDER_RE = re.compile(r"\{([a-z][a-z0-9_]*)\}")

_TOP_LEVEL_KEYS = frozenset(
    {
        "api_version",
        "key",
        "name",
        "version",
        "description",
        "tier",
        "priority",
        "entrypoint",
        "python_dependencies",
        "import_checks",
        "capabilities",
    }
)
_CAPABILITY_KEYS = frozenset({"kind", "match", "operations"})
_MATCH_KEYS = frozenset(
    {"host_tags", "os_families", "extensions", "filenames", "mime_types", "max_bytes", "fallback"}
)
_OPERATION_KEYS = frozenset(
    {"id", "title", "description", "read_only", "mutating", "params_schema", "data_source", "transform"}
)
_DATA_SOURCE_KEYS = frozenset(
    {"kind", "argv", "timeout_seconds", "max_output_bytes", "mode", "offset", "max_bytes", "fallback_stage"}
)
_TRANSFORM_KEYS = frozenset(
    {
        "parser",
        "delimiter",
        "columns",
        "regex",
        "skip_header",
        "max_rows",
        "max_lines",
        "language",
        "ndjson",
        "empty_notice",
        "metrics",
        "view",
    }
)
_VIEW_KEYS = frozenset({"kind", "title"})


class PluginError(RuntimeError):
    """Structured domain error for plugin validation, approval, or execution."""

    def __init__(self, message: str, *, error_code: str = "plugin_failed", status_code: int = 400) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.status_code = status_code


class PluginApprovalError(PluginError):
    def __init__(self, message: str, *, error_code: str = "approval_required") -> None:
        super().__init__(message, error_code=error_code, status_code=409)


class PluginTooLargeError(PluginError):
    def __init__(self, message: str, *, error_code: str = "too_large") -> None:
        super().__init__(message, error_code=error_code, status_code=413)


class PluginUnsupportedError(PluginError):
    def __init__(self, message: str, *, error_code: str = "unsupported", status_code: int = 422) -> None:
        super().__init__(message, error_code=error_code, status_code=status_code)


class PluginExecutionError(PluginError):
    def __init__(self, message: str, *, error_code: str = "plugin_failed", status_code: int = 502) -> None:
        super().__init__(message, error_code=error_code, status_code=status_code)


class PluginDependencyError(PluginError):
    def __init__(self, message: str, *, error_code: str = "needs_attention") -> None:
        super().__init__(message, error_code=error_code, status_code=409)


class _BoundedPluginSafeLoader(yaml.SafeLoader):
    """SafeLoader that rejects YAML anchors/aliases and caps nesting depth."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._composition_depth = 0

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            raise yaml.YAMLError("YAML aliases are not allowed in plugin.yaml")
        event = self.peek_event()
        if getattr(event, "anchor", None) is not None:
            raise yaml.YAMLError("YAML anchors are not allowed in plugin.yaml")
        self._composition_depth += 1
        try:
            if self._composition_depth > MAX_MANIFEST_YAML_DEPTH:
                raise yaml.YAMLError("plugin.yaml nesting is too deep")
            return super().compose_node(parent, index)
        finally:
            self._composition_depth -= 1


def _require_str(value: Any, field: str, *, max_len: int = 200, allow_multiline: bool = False) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"plugin manifest '{field}' must be a string")
    text = value.strip()
    if not text or len(text) > max_len:
        raise ValidationError(f"plugin manifest '{field}' must be 1-{max_len} characters")
    pattern = NOTE_CONTROL_RE if allow_multiline else CONTROL_RE
    if pattern.search(text):
        raise ValidationError(f"plugin manifest '{field}' must not contain control characters")
    return text


def _require_bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"plugin manifest '{field}' must be a boolean")
    return value


def _require_int(value: Any, field: str, *, minimum: int, maximum: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValidationError(f"plugin manifest '{field}' must be an integer")
    if not minimum <= value <= maximum:
        raise ValidationError(f"plugin manifest '{field}' must be between {minimum} and {maximum}")
    return value


def _require_str_list(value: Any, field: str, *, max_items: int = 64, max_len: int = 128) -> list[str]:
    if not isinstance(value, list) or len(value) > max_items:
        raise ValidationError(f"plugin manifest '{field}' must be a list of at most {max_items} strings")
    result: list[str] = []
    for item in value:
        result.append(_require_str(item, field, max_len=max_len))
    return result


def _validate_entrypoint(value: Any, *, root_dir: Path | None) -> str:
    text = _require_str(value, "entrypoint", max_len=160)
    if text.startswith(("/", "\\")) or ":" in text:
        raise ValidationError("plugin entrypoint must be a relative path inside the plugin directory")
    parts = Path(text).parts
    if not parts or any(part in {".", ".."} for part in parts):
        raise ValidationError("plugin entrypoint must not contain '.' or '..' segments")
    if not text.endswith(".py"):
        raise ValidationError("plugin entrypoint must be a .py file")
    normalized = "/".join(parts)
    if root_dir is not None:
        resolved_root = root_dir.resolve()
        candidate = resolved_root.joinpath(*parts)
        if candidate.is_symlink():
            raise ValidationError("plugin entrypoint must not be a symlink")
        resolved = candidate.resolve(strict=False)
        try:
            resolved.relative_to(resolved_root)
        except ValueError as exc:
            raise ValidationError("plugin entrypoint escapes the plugin directory") from exc
        if not resolved.is_file():
            raise ValidationError(f"plugin entrypoint does not exist: {normalized}")
    return normalized


def _validate_dependencies(value: Any) -> list[str]:
    items = _require_str_list(value, "python_dependencies", max_items=32, max_len=128)
    for spec in items:
        if spec.startswith("-") or "://" in spec or " " in spec.split(";")[0].strip() and not _PEP508_SAFE_RE.fullmatch(spec):
            raise ValidationError(f"unsupported python dependency specifier: {spec!r}")
        if not _PEP508_SAFE_RE.fullmatch(spec):
            raise ValidationError(
                f"python dependency {spec!r} must be a simple PEP 508 package specifier without URLs or flags"
            )
    return items


def _validate_params_schema(raw: Any) -> dict[str, dict[str, Any]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > 20:
        raise ValidationError("operation params_schema must be a mapping of at most 20 parameters")
    cleaned: dict[str, dict[str, Any]] = {}
    for raw_name, raw_spec in raw.items():
        name = validate_plugin_operation_id(str(raw_name)).replace("-", "_")
        if not isinstance(raw_spec, dict):
            raise ValidationError(f"parameter {name!r} schema must be a mapping")
        extra = set(raw_spec) - {"type", "required", "default", "pattern", "min", "max", "description"}
        if extra:
            raise ValidationError(f"parameter {name!r} has unknown schema fields: {', '.join(sorted(extra))}")
        param_type = raw_spec.get("type", "string")
        if param_type not in PARAM_TYPES:
            raise ValidationError(f"parameter {name!r} type must be one of {', '.join(PARAM_TYPES)}")
        spec: dict[str, Any] = {
            "type": param_type,
            "required": _require_bool(raw_spec.get("required", False), f"params_schema.{name}.required"),
        }
        if "description" in raw_spec and raw_spec["description"] is not None:
            spec["description"] = _require_str(raw_spec["description"], f"params_schema.{name}.description", max_len=240)
        if "default" in raw_spec and raw_spec["default"] is not None:
            spec["default"] = raw_spec["default"]
        if "pattern" in raw_spec and raw_spec["pattern"] is not None:
            pattern = _require_str(raw_spec["pattern"], f"params_schema.{name}.pattern", max_len=160)
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValidationError(f"parameter {name!r} has an invalid regex pattern: {exc}") from exc
            spec["pattern"] = pattern
        if "min" in raw_spec and raw_spec["min"] is not None:
            spec["min"] = _require_int(raw_spec["min"], f"params_schema.{name}.min", minimum=-10_000_000, maximum=10_000_000)
        if "max" in raw_spec and raw_spec["max"] is not None:
            spec["max"] = _require_int(raw_spec["max"], f"params_schema.{name}.max", minimum=-10_000_000, maximum=10_000_000)
        cleaned[name] = spec
    return cleaned


def _validate_match(raw: Any, cap_kind: str) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValidationError("capability 'match' must be a mapping")
    extra = set(raw) - _MATCH_KEYS
    if extra:
        raise ValidationError(f"capability 'match' has unknown fields: {', '.join(sorted(extra))}")
    cleaned: dict[str, Any] = {}
    if "host_tags" in raw and raw["host_tags"] is not None:
        cleaned["host_tags"] = [item.casefold() for item in _require_str_list(raw["host_tags"], "match.host_tags", max_items=32, max_len=64)]
    if "os_families" in raw and raw["os_families"] is not None:
        cleaned["os_families"] = [item.casefold() for item in _require_str_list(raw["os_families"], "match.os_families", max_items=16, max_len=32)]
    if "extensions" in raw and raw["extensions"] is not None:
        exts = _require_str_list(raw["extensions"], "match.extensions", max_items=64, max_len=32)
        normalized_exts: list[str] = []
        for ext in exts:
            ext_lower = ext.casefold()
            if not _EXTENSION_RE.fullmatch(ext_lower):
                raise ValidationError(f"invalid match extension: {ext!r}")
            normalized_exts.append(ext_lower)
        cleaned["extensions"] = normalized_exts
    if "filenames" in raw and raw["filenames"] is not None:
        if not isinstance(raw["filenames"], list) or len(raw["filenames"]) > 64:
            raise ValidationError("match.filenames must be a list of at most 64 patterns")
        cleaned["filenames"] = [validate_plugin_glob(str(item)) for item in raw["filenames"]]
    if "mime_types" in raw and raw["mime_types"] is not None:
        mimes = _require_str_list(raw["mime_types"], "match.mime_types", max_items=32, max_len=96)
        for mime in mimes:
            if not _MIME_RE.fullmatch(mime.casefold()):
                raise ValidationError(f"invalid match mime_type: {mime!r}")
        cleaned["mime_types"] = [m.casefold() for m in mimes]
    if "max_bytes" in raw and raw["max_bytes"] is not None:
        cleaned["max_bytes"] = validate_plugin_max_bytes(raw["max_bytes"])
    if "fallback" in raw and raw["fallback"] is not None:
        if cap_kind != "file.previewer":
            raise ValidationError("match.fallback is only valid for file.previewer capabilities")
        cleaned["fallback"] = _require_bool(raw["fallback"], "match.fallback")
    return cleaned


def _validate_data_source(raw: Any, *, cap_kind: str, params_schema: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValidationError("operation 'data_source' must be a mapping")
    extra = set(raw) - _DATA_SOURCE_KEYS
    if extra:
        raise ValidationError(f"operation 'data_source' has unknown fields: {', '.join(sorted(extra))}")
    kind = raw.get("kind")
    if kind not in DATA_SOURCE_KINDS:
        raise ValidationError(f"data_source.kind must be one of {', '.join(DATA_SOURCE_KINDS)}")

    # Capability ceiling (P-03): offline file previewers may NEVER run remote shell commands.
    if cap_kind == "file.previewer" and kind not in {"file_slice", "file_stage"}:
        raise ValidationError(
            "file.previewer operations may only use 'file_slice' or 'file_stage' data sources, never ssh_exec"
        )

    cleaned: dict[str, Any] = {"kind": kind}
    if kind == "ssh_exec":
        argv = raw.get("argv")
        if not isinstance(argv, list) or not argv or len(argv) > 64:
            raise ValidationError("ssh_exec data_source requires a non-empty argv list of 1-64 strings")
        validated_argv: list[str] = []
        for item in argv:
            token = _require_str(item, "data_source.argv", max_len=512)
            for placeholder in _PLACEHOLDER_RE.findall(token):
                if placeholder not in params_schema:
                    raise ValidationError(
                        f"argv placeholder '{{{placeholder}}}' is not declared in operation params_schema"
                    )
            validated_argv.append(token)
        cleaned["argv"] = validated_argv
        cleaned["timeout_seconds"] = _require_int(
            raw.get("timeout_seconds", 15), "data_source.timeout_seconds", minimum=1, maximum=120
        )
        cleaned["max_output_bytes"] = _require_int(
            raw.get("max_output_bytes", 262_144), "data_source.max_output_bytes", minimum=1024, maximum=4 * 1024 * 1024
        )
    elif kind == "file_slice":
        mode = raw.get("mode", "head")
        if mode not in FILE_SLICE_MODES:
            raise ValidationError(f"file_slice mode must be one of {', '.join(FILE_SLICE_MODES)}")
        cleaned["mode"] = mode
        cleaned["offset"] = _require_int(raw.get("offset", 0), "data_source.offset", minimum=0, maximum=10**12)
        cleaned["max_bytes"] = validate_plugin_max_bytes(
            raw.get("max_bytes", 262_144), upper=10 * 1024 * 1024
        )
        cleaned["fallback_stage"] = _require_bool(raw.get("fallback_stage", True), "data_source.fallback_stage")
        cleaned["timeout_seconds"] = _require_int(
            raw.get("timeout_seconds", 20), "data_source.timeout_seconds", minimum=1, maximum=120
        )
    elif kind == "file_stage":
        cleaned["max_bytes"] = validate_plugin_max_bytes(
            raw.get("max_bytes", 10 * 1024 * 1024), upper=MAX_PLUGIN_PREVIEW_BYTES
        )
        cleaned["timeout_seconds"] = _require_int(
            raw.get("timeout_seconds", 30), "data_source.timeout_seconds", minimum=1, maximum=120
        )
    else:  # local_metadata
        cleaned["timeout_seconds"] = _require_int(
            raw.get("timeout_seconds", 5), "data_source.timeout_seconds", minimum=1, maximum=30
        )
    return cleaned


def _validate_transform(raw: Any, *, tier: str) -> dict[str, Any] | None:
    if raw is None:
        if tier == "declarative":
            raise ValidationError("declarative plugin operations must declare a 'transform' block")
        return None
    if not isinstance(raw, dict):
        raise ValidationError("operation 'transform' must be a mapping")
    extra = set(raw) - _TRANSFORM_KEYS
    if extra:
        raise ValidationError(f"operation 'transform' has unknown fields: {', '.join(sorted(extra))}")
    parser = raw.get("parser")
    if parser not in TRANSFORM_PARSERS:
        raise ValidationError(f"transform.parser must be one of {', '.join(TRANSFORM_PARSERS)}")
    cleaned: dict[str, Any] = {"parser": parser}
    if "delimiter" in raw and raw["delimiter"] is not None:
        if not isinstance(raw["delimiter"], str) or not raw["delimiter"] or len(raw["delimiter"]) > 16:
            raise ValidationError("transform.delimiter must be a non-empty string up to 16 characters")
        cleaned["delimiter"] = raw["delimiter"]
    if "columns" in raw and raw["columns"] is not None:
        cleaned["columns"] = _require_str_list(raw["columns"], "transform.columns", max_items=32, max_len=64)
    if "regex" in raw and raw["regex"] is not None:
        pattern = _require_str(raw["regex"], "transform.regex", max_len=512)
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValidationError(f"transform.regex is invalid: {exc}") from exc
        cleaned["regex"] = pattern
    if "skip_header" in raw and raw["skip_header"] is not None:
        cleaned["skip_header"] = _require_bool(raw["skip_header"], "transform.skip_header")
    if "max_rows" in raw and raw["max_rows"] is not None:
        cleaned["max_rows"] = _require_int(raw["max_rows"], "transform.max_rows", minimum=1, maximum=2000)
    if "max_lines" in raw and raw["max_lines"] is not None:
        cleaned["max_lines"] = _require_int(raw["max_lines"], "transform.max_lines", minimum=1, maximum=5000)
    if "language" in raw and raw["language"] is not None:
        cleaned["language"] = _require_str(raw["language"], "transform.language", max_len=32)
    if "ndjson" in raw and raw["ndjson"] is not None:
        cleaned["ndjson"] = _require_bool(raw["ndjson"], "transform.ndjson")
    if "empty_notice" in raw and raw["empty_notice"] is not None:
        cleaned["empty_notice"] = _require_str(raw["empty_notice"], "transform.empty_notice", max_len=240)
    if "metrics" in raw and raw["metrics"] is not None:
        if not isinstance(raw["metrics"], list) or len(raw["metrics"]) > 12:
            raise ValidationError("transform.metrics must be a list of at most 12 metric rules")
        metrics_rules: list[dict[str, Any]] = []
        for item in raw["metrics"]:
            if not isinstance(item, dict):
                raise ValidationError("each transform.metrics item must be a mapping")
            m_extra = set(item) - {"label", "aggregation", "column", "unit", "match_value"}
            if m_extra:
                raise ValidationError(f"transform.metrics item has unknown fields: {', '.join(sorted(m_extra))}")
            agg = item.get("aggregation", "count")
            if agg not in {"count", "count_match", "sum", "max", "first"}:
                raise ValidationError(f"unsupported metric aggregation: {agg!r}")
            rule: dict[str, Any] = {
                "label": _require_str(item.get("label"), "transform.metrics.label", max_len=64),
                "aggregation": agg,
            }
            if item.get("column") is not None:
                rule["column"] = _require_str(item["column"], "transform.metrics.column", max_len=64)
            if item.get("unit") is not None:
                rule["unit"] = _require_str(item["unit"], "transform.metrics.unit", max_len=24)
            if item.get("match_value") is not None:
                rule["match_value"] = _require_str(item["match_value"], "transform.metrics.match_value", max_len=64)
            metrics_rules.append(rule)
        cleaned["metrics"] = metrics_rules
    if "view" in raw and raw["view"] is not None:
        view = raw["view"]
        if not isinstance(view, dict):
            raise ValidationError("transform.view must be a mapping")
        v_extra = set(view) - _VIEW_KEYS
        if v_extra:
            raise ValidationError(f"transform.view has unknown fields: {', '.join(sorted(v_extra))}")
        v_kind = view.get("kind")
        if v_kind not in VIEW_KINDS:
            raise ValidationError(f"transform.view.kind must be one of {', '.join(VIEW_KINDS)}")
        v_clean: dict[str, Any] = {"kind": v_kind}
        if view.get("title") is not None:
            v_clean["title"] = _require_str(view["title"], "transform.view.title", max_len=120)
        cleaned["view"] = v_clean
    if parser == "delimited_text" and not cleaned.get("columns"):
        raise ValidationError("delimited_text transform requires 'columns'")
    if parser == "regex_table" and (not cleaned.get("regex") or not cleaned.get("columns")):
        raise ValidationError("regex_table transform requires 'regex' and 'columns'")
    return cleaned


def validate_manifest(raw: Any, *, root_dir: Path | None = None) -> dict[str, Any]:
    """Validate and normalize one parsed plugin.yaml mapping."""
    if not isinstance(raw, dict):
        raise ValidationError("plugin.yaml must be a YAML mapping")
    extra = set(raw) - _TOP_LEVEL_KEYS
    if extra:
        raise ValidationError(f"plugin.yaml has unknown top-level fields: {', '.join(sorted(extra))}")
    if raw.get("api_version") != PLUGIN_API_VERSION:
        raise ValidationError(f"plugin.yaml api_version must be {PLUGIN_API_VERSION!r}")

    key = validate_plugin_key(str(raw.get("key", "")))
    name = _require_str(raw.get("name"), "name", max_len=100)
    version = validate_plugin_version(str(raw.get("version", "")))
    description = _require_str(raw.get("description"), "description", max_len=500, allow_multiline=True)
    tier = raw.get("tier")
    if tier not in PLUGIN_TIERS:
        raise ValidationError(f"plugin.yaml tier must be one of {', '.join(PLUGIN_TIERS)}")
    priority = _require_int(raw.get("priority", 50), "priority", minimum=0, maximum=1000)

    entrypoint: str | None = None
    python_dependencies: list[str] = []
    import_checks: list[str] = []
    if tier == "declarative":
        if raw.get("entrypoint") is not None:
            raise ValidationError("declarative plugins must not declare an 'entrypoint'")
        if raw.get("python_dependencies"):
            raise ValidationError("declarative plugins must not declare 'python_dependencies'")
        if raw.get("import_checks"):
            raise ValidationError("declarative plugins must not declare 'import_checks'")
    else:
        if raw.get("entrypoint") is None:
            raise ValidationError("python_script plugins must declare an 'entrypoint'")
        entrypoint = _validate_entrypoint(raw.get("entrypoint"), root_dir=root_dir)
        if raw.get("python_dependencies") is not None:
            python_dependencies = _validate_dependencies(raw["python_dependencies"])
        if raw.get("import_checks") is not None:
            checks = _require_str_list(raw["import_checks"], "import_checks", max_items=32, max_len=64)
            for mod in checks:
                if not _IMPORT_NAME_RE.fullmatch(mod):
                    raise ValidationError(f"invalid import_check module name: {mod!r}")
            import_checks = checks

    raw_caps = raw.get("capabilities")
    if not isinstance(raw_caps, list) or not raw_caps or len(raw_caps) > 8:
        raise ValidationError("plugin.yaml requires 1-8 entries in 'capabilities'")

    capabilities: list[dict[str, Any]] = []
    seen_op_ids: set[str] = set()
    for cap in raw_caps:
        if not isinstance(cap, dict):
            raise ValidationError("each capability entry must be a mapping")
        c_extra = set(cap) - _CAPABILITY_KEYS
        if c_extra:
            raise ValidationError(f"capability has unknown fields: {', '.join(sorted(c_extra))}")
        cap_kind = cap.get("kind")
        if cap_kind not in CAPABILITY_KINDS:
            raise ValidationError(f"capability.kind must be one of {', '.join(CAPABILITY_KINDS)}")
        match = _validate_match(cap.get("match"), cap_kind)
        raw_ops = cap.get("operations")
        if not isinstance(raw_ops, list) or not raw_ops or len(raw_ops) > 16:
            raise ValidationError(f"capability {cap_kind!r} requires 1-16 operations")
        operations: list[dict[str, Any]] = []
        for op in raw_ops:
            if not isinstance(op, dict):
                raise ValidationError("each operation must be a mapping")
            o_extra = set(op) - _OPERATION_KEYS
            if o_extra:
                raise ValidationError(f"operation has unknown fields: {', '.join(sorted(o_extra))}")
            op_id = validate_plugin_operation_id(str(op.get("id", "")))
            if op_id in seen_op_ids:
                raise ValidationError(f"duplicate operation id in plugin manifest: {op_id!r}")
            seen_op_ids.add(op_id)
            title = _require_str(op.get("title"), f"operations.{op_id}.title", max_len=100)
            op_desc = (
                _require_str(op["description"], f"operations.{op_id}.description", max_len=300)
                if op.get("description") is not None
                else ""
            )
            read_only = _require_bool(op.get("read_only", True), f"operations.{op_id}.read_only")
            mutating = _require_bool(op.get("mutating", not read_only), f"operations.{op_id}.mutating")
            if read_only and mutating:
                raise ValidationError(f"operation {op_id!r} cannot be both read_only and mutating")
            if not read_only and not mutating:
                mutating = True
            if cap_kind == "file.previewer" and (not read_only or mutating):
                raise ValidationError(f"file.previewer operation {op_id!r} must be read_only")
            params_schema = _validate_params_schema(op.get("params_schema"))
            data_source = _validate_data_source(op.get("data_source"), cap_kind=cap_kind, params_schema=params_schema)
            transform = _validate_transform(op.get("transform"), tier=tier)
            operations.append(
                {
                    "id": op_id,
                    "title": title,
                    "description": op_desc,
                    "read_only": read_only,
                    "mutating": mutating,
                    "params_schema": params_schema,
                    "data_source": data_source,
                    "transform": transform,
                }
            )
        capabilities.append({"kind": cap_kind, "match": match, "operations": operations})

    return {
        "api_version": PLUGIN_API_VERSION,
        "key": key,
        "name": name,
        "version": version,
        "description": description,
        "tier": tier,
        "priority": priority,
        "entrypoint": entrypoint,
        "python_dependencies": python_dependencies,
        "import_checks": import_checks,
        "capabilities": capabilities,
    }


def parse_manifest_text(text: str, *, root_dir: Path | None = None) -> dict[str, Any]:
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_MANIFEST_BYTES:
        raise ValidationError(f"plugin.yaml must be at most {MAX_MANIFEST_BYTES} bytes")
    try:
        parsed = yaml.load(text, Loader=_BoundedPluginSafeLoader)
    except (yaml.YAMLError, RecursionError) as exc:
        raise ValidationError(f"plugin.yaml is invalid YAML: {exc}") from exc
    return validate_manifest(parsed, root_dir=root_dir)


def load_manifest_file(path: Path) -> dict[str, Any]:
    manifest_path = Path(path)
    if manifest_path.is_dir():
        manifest_path = manifest_path / "plugin.yaml"
    if manifest_path.is_symlink():
        raise ValidationError(f"plugin manifest must not be a symlink: {manifest_path}")
    if not manifest_path.is_file():
        raise ValidationError(f"plugin.yaml not found: {manifest_path}")
    try:
        size = manifest_path.stat().st_size
    except OSError as exc:
        raise ValidationError(f"cannot stat plugin.yaml: {exc}") from exc
    if size > MAX_MANIFEST_BYTES:
        raise ValidationError(f"plugin.yaml exceeds {MAX_MANIFEST_BYTES} bytes")
    try:
        raw_bytes = manifest_path.read_bytes()
    except OSError as exc:
        raise ValidationError(f"cannot read plugin.yaml: {exc}") from exc
    if len(raw_bytes) > MAX_MANIFEST_BYTES:
        raise ValidationError(f"plugin.yaml exceeds {MAX_MANIFEST_BYTES} bytes")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationError("plugin.yaml must be valid UTF-8") from exc
    return parse_manifest_text(text, root_dir=manifest_path.parent)


def compute_directory_sha256(root: Path) -> str:
    """Compute a deterministic SHA-256 digest over a plugin directory tree.

    Refuses symlinks anywhere inside the tree so a plugin cannot swap its
    approved entrypoint or data files behind an external link.
    """
    base = Path(root)
    if base.is_symlink():
        raise ValidationError(f"plugin directory must not be a symlink: {base}")
    if not base.is_dir():
        raise ValidationError(f"plugin directory does not exist: {base}")

    resolved_base = base.resolve()
    files: list[tuple[str, Path]] = []
    total_bytes = 0
    for current, dirs, filenames in os.walk(resolved_base, followlinks=False):
        current_path = Path(current)
        # Skip ephemeral bytecode caches and macOS Finder metadata.
        filtered_dirs: list[str] = []
        for dirname in sorted(dirs):
            if dirname == "__pycache__":
                continue
            child = current_path / dirname
            if child.is_symlink():
                raise ValidationError(f"plugin directory must not contain symlinks: {child}")
            filtered_dirs.append(dirname)
        dirs[:] = filtered_dirs

        for filename in sorted(filenames):
            if filename == ".DS_Store" or filename.endswith(".pyc"):
                continue
            child = current_path / filename
            if child.is_symlink():
                raise ValidationError(f"plugin directory must not contain symlinks: {child}")
            if not child.is_file():
                raise ValidationError(f"plugin directory contains a non-regular file: {child}")
            rel = child.relative_to(resolved_base).as_posix()
            files.append((rel, child))
            if len(files) > MAX_PLUGIN_TREE_FILES:
                raise ValidationError(f"plugin directory exceeds {MAX_PLUGIN_TREE_FILES} files")

    files.sort(key=lambda item: item[0])
    digest = hashlib.sha256()
    for rel, file_path in files:
        data = file_path.read_bytes()
        total_bytes += len(data)
        if total_bytes > MAX_PLUGIN_TREE_BYTES:
            raise ValidationError(f"plugin directory exceeds {MAX_PLUGIN_TREE_BYTES} bytes")
        digest.update(b"FILE\0")
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(len(data)).encode("ascii"))
        digest.update(b"\0")
        digest.update(data)
        digest.update(b"\n")
    return digest.hexdigest()


def manifest_capabilities(manifest: dict[str, Any]) -> list[str]:
    return [cap["kind"] for cap in manifest.get("capabilities", [])]


def manifest_has_mutating(manifest: dict[str, Any]) -> bool:
    return any(
        op.get("mutating", False)
        for cap in manifest.get("capabilities", [])
        for op in cap.get("operations", [])
    )


def find_operation(manifest: dict[str, Any], operation_id: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(capability, operation)`` for an explicit id or the first operation."""
    caps = manifest.get("capabilities", [])
    if not caps:
        raise ValidationError("plugin declares no capabilities")
    if operation_id is None:
        first_cap = caps[0]
        return first_cap, first_cap["operations"][0]
    target = operation_id.strip().casefold()
    for cap in caps:
        for op in cap.get("operations", []):
            if op["id"].casefold() == target:
                return cap, op
    raise ValidationError(f"plugin {manifest['key']!r} has no operation {operation_id!r}")
