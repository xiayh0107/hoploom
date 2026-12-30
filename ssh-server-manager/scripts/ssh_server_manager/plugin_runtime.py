"""Two-stage Fetch-Transform execution runtime for Tier A and Tier B plugins.

Stage 1 (Kernel Fetch) lives in PluginService / SSHRunner / TransferGate.
Stage 2 (Plugin Transform) lives here:
- Tier A (``declarative``): interpreted purely inside the Hoploom kernel with
  zero local code execution and zero outbound network capability.
- Tier B (``python_script``): single-shot stateless subprocess launched with
  ``python -I <entrypoint>`` after verifying ``approved_sha256 == content_sha256``,
  with a minimal sanitized environment, bounded stdin/stdout/stderr, and
  cross-platform process-group termination on timeout or cancellation.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import os
import posixpath
import re
import secrets
import signal
import struct
import subprocess
import threading
from pathlib import Path
from typing import Any, Mapping

from .host_metadata import sanitize_text
from .plugin_manifest import (
    PluginApprovalError,
    PluginExecutionError,
    VIEW_KINDS,
    compute_directory_sha256,
)
from .validation import ValidationError


MAX_VIEW_BLOCKS = 50
MAX_TABLE_COLUMNS = 32
MAX_TABLE_ROWS = 2000
MAX_CODE_BYTES = 512 * 1024
MAX_MARKDOWN_BYTES = 256 * 1024
MAX_MEDIA_BASE64_BYTES = 7 * 1024 * 1024
MAX_SUBPROCESS_STDIN_BYTES = 4 * 1024 * 1024
MAX_SUBPROCESS_STDOUT_BYTES = 8 * 1024 * 1024
MAX_SUBPROCESS_STDERR_BYTES = 64 * 1024

_LANGUAGE_BY_EXT: dict[str, str] = {
    ".py": "python",
    ".r": "r",
    ".rmd": "rmarkdown",
    ".qmd": "quarto",
    ".js": "javascript",
    ".jsx": "jsx",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".json": "json",
    ".jsonl": "json",
    ".ndjson": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".md": "markdown",
    ".markdown": "markdown",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".sql": "sql",
    ".go": "go",
    ".rs": "rust",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".java": "java",
    ".html": "html",
    ".css": "css",
    ".xml": "xml",
    ".csv": "csv",
    ".tsv": "tsv",
    ".ini": "ini",
    ".cfg": "ini",
    ".conf": "ini",
    ".service": "ini",
}

_MEDIA_MIME_BY_EXT: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
}

_ALLOWED_MEDIA_TYPES = frozenset(_MEDIA_MIME_BY_EXT.values())


# --- ViewBlock validation & normalization -----------------------------------------


def _clean_cell(value: Any, limit: int = 512) -> str:
    if value is None:
        return ""
    return sanitize_text(str(value), limit=limit)


def _clean_multiline(value: Any, limit: int) -> tuple[str, bool]:
    text = str(value)
    # Strip NUL and C0 controls except \t, \n, \r.
    cleaned = "".join(ch for ch in text if ch in ("\t", "\n", "\r") or ord(ch) >= 32 and ord(ch) != 127)
    encoded = cleaned.encode("utf-8", "replace")
    if len(encoded) > limit:
        return encoded[:limit].decode("utf-8", "ignore"), True
    return cleaned, False


def normalize_view_blocks(raw_blocks: Any) -> tuple[list[dict[str, Any]], bool]:
    """Strictly validate and bound a list of Tier 1 ViewBlocks."""
    if not isinstance(raw_blocks, list):
        raise PluginExecutionError("plugin output 'blocks' must be a list", error_code="invalid_output")
    if len(raw_blocks) > MAX_VIEW_BLOCKS:
        raw_blocks = raw_blocks[:MAX_VIEW_BLOCKS]
        any_truncated = True
    else:
        any_truncated = False

    blocks: list[dict[str, Any]] = []
    for raw in raw_blocks:
        if not isinstance(raw, dict):
            raise PluginExecutionError("each ViewBlock must be an object", error_code="invalid_output")
        kind = raw.get("kind")
        if kind not in VIEW_KINDS:
            raise PluginExecutionError(f"unsupported ViewBlock kind: {kind!r}", error_code="invalid_output")
        title = sanitize_text(raw["title"], limit=120) if isinstance(raw.get("title"), str) and raw["title"].strip() else None

        if kind == "metrics":
            items = raw.get("items")
            if not isinstance(items, list):
                raise PluginExecutionError("metrics block requires 'items' list", error_code="invalid_output")
            cleaned_items: list[dict[str, Any]] = []
            for item in items[:24]:
                if not isinstance(item, dict):
                    continue
                tone = item.get("tone") or "neutral"
                if tone not in {"ok", "warn", "danger", "neutral"}:
                    tone = "neutral"
                cleaned_items.append(
                    {
                        "label": _clean_cell(item.get("label", ""), 80),
                        "value": _clean_cell(item.get("value", ""), 120),
                        "unit": _clean_cell(item["unit"], 24) if item.get("unit") is not None else None,
                        "tone": tone,
                    }
                )
            blocks.append({"kind": "metrics", "title": title, "items": cleaned_items})

        elif kind == "key_value":
            items = raw.get("items")
            if not isinstance(items, list):
                raise PluginExecutionError("key_value block requires 'items' list", error_code="invalid_output")
            cleaned_kv: list[dict[str, Any]] = []
            for item in items[:100]:
                if not isinstance(item, dict):
                    continue
                cleaned_kv.append(
                    {
                        "key": _clean_cell(item.get("key", ""), 80),
                        "value": _clean_cell(item.get("value", ""), 512),
                        "mono": bool(item.get("mono", False)),
                    }
                )
            blocks.append({"kind": "key_value", "title": title, "items": cleaned_kv})

        elif kind == "table":
            columns = raw.get("columns")
            rows = raw.get("rows")
            if not isinstance(columns, list) or not isinstance(rows, list):
                raise PluginExecutionError("table block requires 'columns' and 'rows' lists", error_code="invalid_output")
            clean_cols = [_clean_cell(col, 64) for col in columns[:MAX_TABLE_COLUMNS]]
            truncated = bool(raw.get("truncated", False))
            if len(rows) > MAX_TABLE_ROWS:
                rows = rows[:MAX_TABLE_ROWS]
                truncated = True
            clean_rows: list[list[str]] = []
            for row in rows:
                if not isinstance(row, list):
                    continue
                values = [_clean_cell(cell, 512) for cell in row[: len(clean_cols)]]
                while len(values) < len(clean_cols):
                    values.append("")
                clean_rows.append(values)
            total_rows = raw.get("total_rows")
            if not isinstance(total_rows, int) or isinstance(total_rows, bool) or total_rows < len(clean_rows):
                total_rows = len(clean_rows)
            if truncated:
                any_truncated = True
            blocks.append(
                {
                    "kind": "table",
                    "title": title,
                    "columns": clean_cols,
                    "rows": clean_rows,
                    "truncated": truncated,
                    "total_rows": total_rows,
                }
            )

        elif kind == "code":
            text, cut = _clean_multiline(raw.get("text", ""), MAX_CODE_BYTES)
            truncated = bool(raw.get("truncated", False)) or cut
            if truncated:
                any_truncated = True
            line_start = raw.get("line_start")
            if not isinstance(line_start, int) or isinstance(line_start, bool) or line_start < 1:
                line_start = 1
            language = _clean_cell(raw["language"], 32) if raw.get("language") else None
            blocks.append(
                {
                    "kind": "code",
                    "title": title,
                    "language": language,
                    "text": text,
                    "line_start": line_start,
                    "truncated": truncated,
                }
            )

        elif kind == "markdown":
            text, cut = _clean_multiline(raw.get("text", ""), MAX_MARKDOWN_BYTES)
            if cut:
                any_truncated = True
            blocks.append({"kind": "markdown", "title": title, "text": text})

        elif kind == "media":
            media_type = str(raw.get("media_type", "")).strip().casefold()
            if media_type not in _ALLOWED_MEDIA_TYPES:
                raise PluginExecutionError(
                    f"unsupported media_type in media block: {media_type!r}",
                    error_code="invalid_output",
                )
            b64 = raw.get("bytes_base64")
            if b64 is not None:
                if not isinstance(b64, str) or len(b64) > MAX_MEDIA_BASE64_BYTES:
                    raise PluginExecutionError("media block bytes_base64 exceeds safety limit", error_code="invalid_output")
                try:
                    base64.b64decode(b64.encode("ascii"), validate=True)
                except Exception as exc:
                    raise PluginExecutionError("media block bytes_base64 is not valid base64", error_code="invalid_output") from exc
            width = raw.get("width") if isinstance(raw.get("width"), int) and not isinstance(raw.get("width"), bool) else None
            height = raw.get("height") if isinstance(raw.get("height"), int) and not isinstance(raw.get("height"), bool) else None
            size_bytes = raw.get("size_bytes") if isinstance(raw.get("size_bytes"), int) and not isinstance(raw.get("size_bytes"), bool) else None
            blocks.append(
                {
                    "kind": "media",
                    "title": title,
                    "media_type": media_type,
                    "bytes_base64": b64,
                    "filename": _clean_cell(raw["filename"], 256) if raw.get("filename") else None,
                    "size_bytes": size_bytes,
                    "width": width,
                    "height": height,
                }
            )

        elif kind == "tunnel_hint":
            local_port = raw.get("local_port")
            remote_port = raw.get("remote_port")
            if not isinstance(local_port, int) or isinstance(local_port, bool):
                local_port = None
            if not isinstance(remote_port, int) or isinstance(remote_port, bool):
                remote_port = None
            blocks.append(
                {
                    "kind": "tunnel_hint",
                    "title": title,
                    "tunnel_name": _clean_cell(raw["tunnel_name"], 64) if raw.get("tunnel_name") else None,
                    "forward": _clean_cell(raw["forward"], 160) if raw.get("forward") else None,
                    "local_port": local_port,
                    "remote_host": _clean_cell(raw["remote_host"], 120) if raw.get("remote_host") else None,
                    "remote_port": remote_port,
                    "running": bool(raw.get("running", False)),
                    "command": _clean_cell(raw["command"], 240) if raw.get("command") else None,
                    "note": _clean_cell(raw["note"], 300) if raw.get("note") else None,
                }
            )

        elif kind == "notice":
            tone = raw.get("tone") or "info"
            if tone not in {"info", "warn", "danger", "ok"}:
                tone = "info"
            blocks.append(
                {
                    "kind": "notice",
                    "title": title,
                    "tone": tone,
                    "message": _clean_cell(raw.get("message", ""), 1000),
                }
            )

    return blocks, any_truncated


# --- Pure-Python image inspection -------------------------------------------------


def detect_image_info(data: bytes, filename: str | None = None) -> tuple[str | None, int | None, int | None]:
    """Detect raster image MIME type and pixel dimensions from header bytes."""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        width, height = struct.unpack(">II", data[16:24])
        return "image/png", width, height
    if data.startswith((b"GIF87a", b"GIF89a")) and len(data) >= 10:
        width, height = struct.unpack("<HH", data[6:10])
        return "image/gif", width, height
    if data.startswith(b"\xff\xd8"):
        width, height = _jpeg_dimensions(data)
        return "image/jpeg", width, height
    if data.startswith(b"RIFF") and len(data) >= 30 and data[8:12] == b"WEBP":
        width, height = _webp_dimensions(data)
        return "image/webp", width, height
    if data.startswith(b"BM") and len(data) >= 26:
        width, height = struct.unpack("<ii", data[18:26])
        return "image/bmp", abs(width), abs(height)
    if data.startswith(b"\x00\x00\x01\x00") and len(data) >= 8:
        width = data[6] or 256
        height = data[7] or 256
        return "image/x-icon", width, height
    if filename:
        ext = posixpath.splitext(filename)[1].casefold()
        if ext in _MEDIA_MIME_BY_EXT:
            return _MEDIA_MIME_BY_EXT[ext], None, None
    return None, None, None


def _jpeg_dimensions(data: bytes) -> tuple[int | None, int | None]:
    idx = 2
    length = len(data)
    while idx + 4 < length:
        if data[idx] != 0xFF:
            idx += 1
            continue
        while idx < length and data[idx] == 0xFF:
            idx += 1
        if idx >= length:
            break
        marker = data[idx]
        idx += 1
        if marker in {0xD8, 0xD9} or 0xD0 <= marker <= 0xD7:
            continue
        if idx + 2 > length:
            break
        seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
        if seg_len < 2 or idx + seg_len > length:
            break
        if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
            if seg_len >= 7:
                height, width = struct.unpack(">HH", data[idx + 3 : idx + 7])
                return width, height
            break
        idx += seg_len
    return None, None


def _webp_dimensions(data: bytes) -> tuple[int | None, int | None]:
    chunk = data[12:16]
    if chunk == b"VP8 " and len(data) >= 30:
        width, height = struct.unpack("<HH", data[26:30])
        return width & 0x3FFF, height & 0x3FFF
    if chunk == b"VP8L" and len(data) >= 25:
        bits = struct.unpack("<I", data[21:25])[0]
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8X" and len(data) >= 30:
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        return width, height
    return None, None


# --- Parameter validation & argv substitution ------------------------------------


def validate_operation_params(operation: dict[str, Any], supplied: Mapping[str, Any] | None) -> dict[str, Any]:
    schema = operation.get("params_schema") or {}
    provided = dict(supplied or {})
    extra = sorted(set(provided) - set(schema))
    if extra:
        raise ValidationError(f"unknown operation parameters: {', '.join(extra)}")
    resolved: dict[str, Any] = {}
    for name, spec in schema.items():
        if name not in provided or provided[name] is None:
            if "default" in spec:
                value = spec["default"]
            elif spec.get("required"):
                raise ValidationError(f"missing required parameter: {name}")
            else:
                continue
        else:
            value = provided[name]

        expected = spec["type"]
        if expected == "string":
            if not isinstance(value, str):
                raise ValidationError(f"parameter {name!r} must be a string")
            if len(value) > 512 or any(ord(c) < 32 or ord(c) == 127 for c in value):
                raise ValidationError(f"parameter {name!r} contains disallowed control characters")
            if spec.get("pattern") and not re.fullmatch(spec["pattern"], value):
                raise ValidationError(f"parameter {name!r} does not match expected format")
        elif expected == "integer":
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValidationError(f"parameter {name!r} must be an integer")
            if spec.get("min") is not None and value < spec["min"]:
                raise ValidationError(f"parameter {name!r} must be >= {spec['min']}")
            if spec.get("max") is not None and value > spec["max"]:
                raise ValidationError(f"parameter {name!r} must be <= {spec['max']}")
        elif expected == "boolean":
            if not isinstance(value, bool):
                raise ValidationError(f"parameter {name!r} must be a boolean")
        resolved[name] = value
    return resolved


def render_argv(template: list[str], params: Mapping[str, Any]) -> list[str]:
    """Substitute validated parameters into individual argv items (never shell-joined)."""
    rendered: list[str] = []
    for token in template:
        def _sub(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in params:
                raise ValidationError(f"missing value for argv placeholder '{{{key}}}'")
            return str(params[key])

        rendered.append(re.sub(r"\{([a-z][a-z0-9_]*)\}", _sub, token))
    return rendered


# --- Tier A Declarative Transform Engine -----------------------------------------


def _compute_metrics(rules: list[dict[str, Any]], columns: list[str], rows: list[list[str]]) -> dict[str, Any] | None:
    if not rules:
        return None
    col_idx = {name: i for i, name in enumerate(columns)}
    items: list[dict[str, Any]] = []
    for rule in rules:
        agg = rule["aggregation"]
        col = rule.get("column")
        idx = col_idx.get(col) if col else None
        if agg == "count":
            val = str(len(rows))
        elif agg == "count_match" and idx is not None:
            needle = (rule.get("match_value") or "").casefold()
            val = str(sum(1 for row in rows if idx < len(row) and row[idx].strip().casefold() == needle))
        elif agg in {"sum", "max"} and idx is not None:
            nums: list[float] = []
            for row in rows:
                if idx < len(row):
                    m = re.search(r"-?\d+(?:\.\d+)?", row[idx])
                    if m:
                        nums.append(float(m.group(0)))
            if not nums:
                val = "0"
            else:
                number = sum(nums) if agg == "sum" else max(nums)
                val = str(int(number)) if number.is_integer() else f"{number:.1f}"
        elif agg == "first" and idx is not None and rows and idx < len(rows[0]):
            val = rows[0][idx]
        else:
            val = "—"
        items.append({"label": rule["label"], "value": val, "unit": rule.get("unit"), "tone": "neutral"})
    return {"kind": "metrics", "items": items}


def _infer_language(filename: str | None, fallback: str | None = None) -> str | None:
    if fallback:
        return fallback
    if not filename:
        return None
    base = posixpath.basename(filename)
    if base.lower() == "dockerfile":
        return "dockerfile"
    if base.lower() == "makefile":
        return "makefile"
    ext = posixpath.splitext(base)[1].casefold()
    return _LANGUAGE_BY_EXT.get(ext)


def _result_table(text: str, language: str, partial: bool) -> dict[str, Any] | None:
    """Offer a small table alongside the source, never interpreting formulas."""
    if "\ufffd" in text or "\0" in text:
        return None
    if partial:
        # A slice can stop halfway through a field, including a quoted newline.
        # Require the last physical line to end, then let strict CSV discard
        # any final open quote. Never promote a partial record to a data row.
        text = text[:max(text.rfind("\n"), text.rfind("\r")) + 1]
    stream = io.StringIO(text.removeprefix("\ufeff"), newline="")
    reader = csv.reader(stream, delimiter="," if language == "csv" else "\t", strict=True)
    columns: list[str] = []
    rows: list[list[str]] = []
    try:
        for record in reader:
            if not record:
                continue
            if not columns:
                if not 2 <= len(record) <= MAX_TABLE_COLUMNS or any(len(v) > 64 for v in record):
                    return None
                columns = [_clean_cell(v, 64) for v in record]
                if not all(columns) or len(set(columns)) != len(columns):
                    return None
            elif len(rows) == 200:
                partial = True
                break
            elif len(record) != len(columns) or any(len(v) > 512 for v in record):
                return None
            else:
                rows.append([re.sub(r"[\r\n\t]+", " ", v) for v in record])
    except csv.Error as exc:
        if not partial or str(exc) != "unexpected end of data":
            return None
    if not rows:
        return None
    return {
        "kind": "table", "title": language.upper(), "columns": columns,
        "rows": rows, "total_rows": len(rows), "truncated": partial,
    }


def run_declarative_transform(
    operation: dict[str, Any],
    fetched: dict[str, Any],
) -> dict[str, Any]:
    """Transform Stage-1 fetched data into normalized Tier 1 ViewBlocks."""
    transform = operation.get("transform") or {}
    parser = transform.get("parser", "raw_text")
    view = transform.get("view") or {}
    title = view.get("title") or operation.get("title") or "Result"
    blocks: list[dict[str, Any]] = []
    truncated = bool(fetched.get("truncated", False))

    if fetched.get("notice"):
        blocks.append({"kind": "notice", "tone": "info", "message": str(fetched["notice"])})

    if parser == "delimited_text":
        text = str(fetched.get("text") or "")
        delimiter = transform.get("delimiter", "|")
        columns = list(transform.get("columns") or [])
        max_rows = int(transform.get("max_rows") or MAX_TABLE_ROWS)
        lines = [line for line in text.splitlines() if line.strip()]
        if transform.get("skip_header") and lines:
            lines = lines[1:]
        total_rows = len(lines)
        if total_rows > max_rows:
            lines = lines[:max_rows]
            truncated = True
        rows: list[list[str]] = []
        for line in lines:
            if delimiter == "whitespace":
                parts = line.split(None, max(len(columns) - 1, 1))
            else:
                parts = [part.strip() for part in line.split(delimiter, max(len(columns) - 1, 1))]
            rows.append(parts)
        metric_block = _compute_metrics(transform.get("metrics") or [], columns, rows)
        if metric_block:
            blocks.append(metric_block)
        if not rows and transform.get("empty_notice"):
            blocks.append({"kind": "notice", "tone": "info", "message": transform["empty_notice"]})
        else:
            blocks.append(
                {
                    "kind": "table",
                    "title": title,
                    "columns": columns,
                    "rows": rows,
                    "truncated": truncated,
                    "total_rows": total_rows,
                }
            )
        summary = f"{total_rows} row(s)"

    elif parser == "regex_table":
        text = str(fetched.get("text") or "")
        pattern = re.compile(transform["regex"])
        columns = list(transform.get("columns") or [])
        max_rows = int(transform.get("max_rows") or MAX_TABLE_ROWS)
        rows = []
        total_rows = 0
        for line in text.splitlines():
            if not line.strip():
                continue
            match = pattern.match(line[:4096])
            if not match:
                continue
            total_rows += 1
            if len(rows) < max_rows:
                rows.append([part.strip() if part is not None else "" for part in match.groups()])
            else:
                truncated = True
        metric_block = _compute_metrics(transform.get("metrics") or [], columns, rows)
        if metric_block:
            blocks.append(metric_block)
        if not rows and transform.get("empty_notice"):
            blocks.append({"kind": "notice", "tone": "info", "message": transform["empty_notice"]})
        else:
            blocks.append(
                {
                    "kind": "table",
                    "title": title,
                    "columns": columns,
                    "rows": rows,
                    "truncated": truncated,
                    "total_rows": total_rows,
                }
            )
        summary = f"{total_rows} row(s)"

    elif parser == "json":
        text = str(fetched.get("text") or "").strip()
        columns = list(transform.get("columns") or [])
        if not text:
            blocks.append(
                {
                    "kind": "notice",
                    "tone": "info",
                    "message": transform.get("empty_notice") or "No JSON output returned.",
                }
            )
            summary = "Empty output"
        else:
            try:
                if transform.get("ndjson"):
                    parsed = [json.loads(line) for line in text.splitlines() if line.strip()]
                else:
                    parsed = json.loads(text)
            except ValueError:
                blocks.append({"kind": "code", "title": title, "language": "json", "text": text, "truncated": truncated})
                summary = "Unparsed text output"
            else:
                if isinstance(parsed, list) and columns:
                    max_rows = int(transform.get("max_rows") or MAX_TABLE_ROWS)
                    total_rows = len(parsed)
                    if total_rows > max_rows:
                        parsed = parsed[:max_rows]
                        truncated = True
                    rows = [
                        [str(item.get(col, "")) if isinstance(item, dict) else str(item) for col in columns]
                        for item in parsed
                    ]
                    blocks.append(
                        {
                            "kind": "table",
                            "title": title,
                            "columns": columns,
                            "rows": rows,
                            "truncated": truncated,
                            "total_rows": total_rows,
                        }
                    )
                    summary = f"{total_rows} record(s)"
                elif isinstance(parsed, dict) and view.get("kind") == "key_value":
                    blocks.append(
                        {
                            "kind": "key_value",
                            "title": title,
                            "items": [{"key": str(k), "value": json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)} for k, v in parsed.items()],
                        }
                    )
                    summary = f"{len(parsed)} field(s)"
                else:
                    pretty = json.dumps(parsed, indent=2, ensure_ascii=False)
                    blocks.append({"kind": "code", "title": title, "language": "json", "text": pretty, "truncated": truncated})
                    summary = "JSON preview"

    elif parser in {"lines", "raw_text"}:
        raw_bytes: bytes | None = fetched.get("raw_bytes")
        filename = fetched.get("filename") or fetched.get("remote_path")
        file_meta = fetched.get("file_meta")
        if isinstance(file_meta, dict):
            kv_items = [
                {"key": "Path", "value": str(file_meta.get("path") or ""), "mono": True},
                {"key": "Size", "value": f"{file_meta.get('size', 0)} bytes"},
            ]
            if fetched.get("channel"):
                kv_items.append({"key": "Channel", "value": str(fetched["channel"])})
            if file_meta.get("modified_at"):
                kv_items.append({"key": "Modified", "value": str(file_meta["modified_at"])})
            blocks.append({"kind": "key_value", "title": "File metadata", "items": kv_items})

        is_binary = False
        if raw_bytes is not None:
            sample = raw_bytes[:8192]
            if b"\x00" in sample:
                is_binary = True
            text = raw_bytes.decode("utf-8", errors="replace")
        else:
            text = str(fetched.get("text") or "")

        if is_binary:
            blocks.append(
                {
                    "kind": "notice",
                    "tone": "warn",
                    "message": "Binary content detected (contains NUL bytes). Download the file or select a format-specific preview plugin.",
                }
            )
            summary = "Binary file"
        else:
            max_lines = int(transform.get("max_lines") or 1000)
            # Count physical lines without changing CSV delimiters or Unicode fields.
            lines = io.StringIO(text, newline="").readlines()
            if len(lines) > max_lines:
                lines = lines[:max_lines]
                truncated = True
                text = "".join(lines)
            language = _infer_language(filename, transform.get("language"))
            if language == "markdown" and view.get("kind") != "code":
                blocks.append({"kind": "markdown", "title": title, "text": text})
            elif language == "markdown" and filename and str(filename).casefold().endswith((".md", ".markdown")):
                blocks.append({"kind": "markdown", "title": title, "text": text})
                blocks.append(
                    {
                        "kind": "code",
                        "title": "Markdown source",
                        "language": "markdown",
                        "text": text,
                        "line_start": int(fetched.get("line_start") or 1),
                        "truncated": truncated,
                    }
                )
            else:
                blocks.append(
                    {
                        "kind": "code",
                        "title": title,
                        "language": language,
                        "text": text,
                        "line_start": int(fetched.get("line_start") or 1),
                        "truncated": truncated,
                    }
                )
            if language in {"csv", "tsv"} and not fetched.get("offset") and raw_bytes is not None:
                table = _result_table(text, language, truncated)
                if table:
                    blocks.append(table)
            if truncated:
                blocks.append(
                    {
                        "kind": "notice",
                        "tone": "info",
                        "message": "Preview output was truncated to stay within the safe preview limit.",
                    }
                )
            summary = f"{len(lines)} line(s)"

    elif parser == "media_bytes":
        raw_bytes = fetched.get("raw_bytes")
        staged_path = fetched.get("staged_path")
        if raw_bytes is None and staged_path:
            raw_bytes = Path(staged_path).read_bytes()
        raw_bytes = raw_bytes or b""
        filename = fetched.get("filename") or posixpath.basename(str(fetched.get("remote_path") or "image"))
        mime, width, height = detect_image_info(raw_bytes, filename)
        if mime is None or mime not in _ALLOWED_MEDIA_TYPES:
            blocks.append(
                {
                    "kind": "notice",
                    "tone": "warn",
                    "message": "File does not match a supported raster image signature (PNG, JPEG, GIF, WebP, BMP, ICO).",
                }
            )
            summary = "Unsupported image format"
        else:
            meta_items = [
                {"key": "File", "value": filename, "mono": True},
                {"key": "Type", "value": mime},
                {"key": "Size", "value": f"{len(raw_bytes)} bytes"},
            ]
            if width and height:
                meta_items.append({"key": "Dimensions", "value": f"{width} × {height} px"})
            blocks.append({"kind": "key_value", "title": "Image metadata", "items": meta_items})
            blocks.append(
                {
                    "kind": "media",
                    "title": title,
                    "media_type": mime,
                    "bytes_base64": base64.b64encode(raw_bytes).decode("ascii"),
                    "filename": filename,
                    "size_bytes": len(raw_bytes),
                    "width": width,
                    "height": height,
                }
            )
            summary = f"{mime} ({width}×{height})" if width and height else mime

    elif parser == "tunnel_hint":
        host_alias = str(fetched.get("host_alias") or "")
        tunnels = list(fetched.get("tunnels") or [])
        if not tunnels:
            blocks.append(
                {
                    "kind": "notice",
                    "tone": "info",
                    "message": transform.get("empty_notice")
                    or f"No saved port forwards for {host_alias}.",
                }
            )
            blocks.append(
                {
                    "kind": "tunnel_hint",
                    "title": "Suggested loopback forward",
                    "tunnel_name": f"{host_alias}-webui" if host_alias else "webui",
                    "forward": "127.0.0.1:8888:127.0.0.1:8888",
                    "local_port": 8888,
                    "remote_host": "127.0.0.1",
                    "remote_port": 8888,
                    "running": False,
                    "command": f"hoploom tunnel add {host_alias}-webui --server {host_alias} --local 8888:127.0.0.1:8888",
                    "note": "Save a local loopback tunnel profile, then open it from your terminal.",
                }
            )
            summary = "0 saved tunnels"
        else:
            running_count = sum(1 for t in tunnels if t.get("running"))
            blocks.append(
                {
                    "kind": "metrics",
                    "items": [
                        {"label": "Saved tunnels", "value": str(len(tunnels)), "tone": "neutral"},
                        {"label": "Running", "value": str(running_count), "tone": "ok" if running_count else "neutral"},
                    ],
                }
            )
            for item in tunnels:
                name = item.get("name") or ""
                is_running = bool(item.get("running"))
                blocks.append(
                    {
                        "kind": "tunnel_hint",
                        "title": name or "Tunnel",
                        "tunnel_name": name,
                        "forward": item.get("forward"),
                        "local_port": item.get("bind_port"),
                        "remote_host": item.get("remote_host"),
                        "remote_port": item.get("remote_port"),
                        "running": is_running,
                        "command": f"hoploom tunnel {'close' if is_running else 'open'} {name}",
                        "note": item.get("notes") or ("Active on loopback" if is_running else "Saved profile (stopped)"),
                    }
                )
            summary = f"{running_count}/{len(tunnels)} running"
    else:
        raise PluginExecutionError(f"unsupported declarative parser: {parser!r}", error_code="invalid_manifest")

    normalized_blocks, cut = normalize_view_blocks(blocks)
    return {
        "ok": True,
        "summary": summary,
        "truncated": truncated or cut,
        "blocks": normalized_blocks,
    }


# --- Tier B Hash-Locked Stateless Subprocess Runtime -----------------------------


def _sanitized_subprocess_env(temp_dir: Path) -> dict[str, str]:
    """Minimal environment for Tier B subprocesses—zero credentials or Hoploom env vars."""
    env: dict[str, str] = {
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
        "TMPDIR": str(temp_dir),
        "TEMP": str(temp_dir),
        "TMP": str(temp_dir),
    }
    if os.name == "nt":
        for key in ("SYSTEMROOT", "COMSPEC", "WINDIR"):
            if key in os.environ:
                env[key] = os.environ[key]
        env["PATH"] = os.environ.get("SYSTEMROOT", r"C:\Windows") + r"\System32"
    else:
        env["PATH"] = "/usr/bin:/bin"
    return env


def _kill_process_tree(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            try:
                process.kill()
            except OSError:
                pass
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except OSError:
        try:
            process.terminate()
        except OSError:
            pass
    try:
        process.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            try:
                process.kill()
            except OSError:
                pass


def run_python_script_plugin(
    *,
    plugin_record: dict[str, Any],
    manifest: dict[str, Any],
    python_executable: Path,
    payload: dict[str, Any],
    work_dir: Path,
    timeout_seconds: int = 20,
    cancel: threading.Event | None = None,
) -> dict[str, Any]:
    """Execute one approved Tier B Python plugin in isolated stateless ``python -I`` mode."""
    root_path_str = plugin_record.get("root_path")
    if not root_path_str:
        raise PluginApprovalError(
            f"python_script plugin {manifest['key']!r} has no local root directory",
            error_code="approval_required",
        )
    root_dir = Path(root_path_str)
    approved_sha = plugin_record.get("approved_sha256")
    if not approved_sha:
        raise PluginApprovalError(
            f"plugin {manifest['key']!r} requires human approval before execution; "
            f"run 'hoploom plugin approve {manifest['key']}' after reviewing its code",
            error_code="approval_required",
        )
    try:
        current_sha = compute_directory_sha256(root_dir)
    except ValidationError as exc:
        raise PluginApprovalError(str(exc), error_code="hash_mismatch") from exc
    if not secrets.compare_digest(current_sha, approved_sha):
        raise PluginApprovalError(
            f"plugin {manifest['key']!r} files changed since approval (expected {approved_sha[:12]}, "
            f"found {current_sha[:12]}); review and re-approve before running",
            error_code="hash_mismatch",
        )

    entrypoint = manifest.get("entrypoint")
    if not entrypoint:
        raise PluginExecutionError("python_script manifest is missing entrypoint", error_code="invalid_manifest")
    script_path = (root_dir.resolve() / entrypoint).resolve()
    try:
        script_path.relative_to(root_dir.resolve())
    except ValueError as exc:
        raise PluginApprovalError("plugin entrypoint escapes its directory", error_code="hash_mismatch") from exc
    if not script_path.is_file():
        raise PluginApprovalError(f"plugin entrypoint missing: {entrypoint}", error_code="hash_mismatch")

    stdin_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(stdin_bytes) > MAX_SUBPROCESS_STDIN_BYTES:
        raise PluginExecutionError("plugin stdin payload exceeds safety bound", error_code="too_large", status_code=413)

    command = [str(python_executable), "-I", str(script_path)]
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "cwd": str(work_dir),
        "env": _sanitized_subprocess_env(work_dir),
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    try:
        process = subprocess.Popen(command, **popen_kwargs)
    except OSError as exc:
        raise PluginExecutionError(f"failed to start plugin interpreter: {exc}", error_code="plugin_failed") from exc

    stdout_buf = bytearray()
    stderr_buf = bytearray()
    exceeded = threading.Event()

    def _read_stream(pipe, dest: bytearray, limit: int) -> None:
        try:
            while True:
                chunk = pipe.read(65536)
                if not chunk:
                    break
                remaining = limit - len(dest)
                if remaining > 0:
                    dest.extend(chunk[:remaining])
                if len(chunk) > remaining:
                    exceeded.set()
                    _kill_process_tree(process)
                    break
        except (OSError, ValueError):
            pass
        finally:
            try:
                pipe.close()
            except OSError:
                pass

    def _write_stdin() -> None:
        try:
            assert process.stdin is not None
            process.stdin.write(stdin_bytes)
            process.stdin.close()
        except (OSError, ValueError):
            pass

    threads = [
        threading.Thread(target=_read_stream, args=(process.stdout, stdout_buf, MAX_SUBPROCESS_STDOUT_BYTES), daemon=True),
        threading.Thread(target=_read_stream, args=(process.stderr, stderr_buf, MAX_SUBPROCESS_STDERR_BYTES), daemon=True),
        threading.Thread(target=_write_stdin, daemon=True),
    ]
    for thread in threads:
        thread.start()

    timed_out = False
    canceled = False
    deadline_step = 0.1
    elapsed = 0.0
    try:
        while process.poll() is None:
            if cancel is not None and cancel.is_set():
                canceled = True
                _kill_process_tree(process)
                break
            if elapsed >= timeout_seconds:
                timed_out = True
                _kill_process_tree(process)
                break
            try:
                process.wait(timeout=min(deadline_step, max(0.01, timeout_seconds - elapsed)))
            except subprocess.TimeoutExpired:
                elapsed += deadline_step
    finally:
        if process.poll() is None:
            _kill_process_tree(process)
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass
        for thread in threads:
            thread.join(timeout=1)

    if canceled:
        raise PluginExecutionError("plugin execution was canceled", error_code="canceled", status_code=499)
    if timed_out:
        raise PluginExecutionError(
            f"plugin {manifest['key']!r} exceeded {timeout_seconds}s timeout and was terminated",
            error_code="timeout",
            status_code=504,
        )
    if exceeded.is_set():
        raise PluginExecutionError(
            f"plugin {manifest['key']!r} output exceeded the {MAX_SUBPROCESS_STDOUT_BYTES} byte limit",
            error_code="output_too_large",
            status_code=502,
        )
    if process.returncode != 0:
        diag = sanitize_text(stderr_buf.decode("utf-8", errors="replace"), limit=400)
        raise PluginExecutionError(
            f"plugin {manifest['key']!r} exited with status {process.returncode}" + (f": {diag}" if diag else ""),
            error_code="plugin_failed",
            status_code=502,
        )

    raw_text = stdout_buf.decode("utf-8", errors="replace").strip()
    try:
        document = json.loads(raw_text)
    except ValueError as exc:
        raise PluginExecutionError(
            f"plugin {manifest['key']!r} did not emit valid JSON on stdout",
            error_code="invalid_output",
            status_code=502,
        ) from exc
    if not isinstance(document, dict):
        raise PluginExecutionError("plugin response must be a JSON object", error_code="invalid_output")
    if document.get("ok") is False:
        msg = sanitize_text(str(document.get("message") or "plugin reported failure"), limit=400)
        code = sanitize_text(str(document.get("error_code") or "plugin_failed"), limit=64)
        raise PluginExecutionError(msg, error_code=code, status_code=502)

    blocks, cut = normalize_view_blocks(document.get("blocks", []))
    summary = sanitize_text(str(document.get("summary") or ""), limit=240)
    return {
        "ok": True,
        "summary": summary,
        "truncated": bool(document.get("truncated", False)) or cut,
        "blocks": blocks,
    }
