"""Read-only archive table-of-contents previewer (never extracts to disk)."""

from __future__ import annotations

import datetime
import gzip
import json
import sys
import tarfile
import zipfile
from pathlib import Path

MAX_ENTRIES = 500


def main() -> None:
    payload = json.loads(sys.stdin.read() or "{}")
    file_info = payload.get("file") or {}
    staged = file_info.get("staged_path")
    filename = str(file_info.get("filename") or "archive")
    if not staged or not Path(staged).is_file():
        print(json.dumps({"ok": False, "error_code": "missing_file", "message": "staged archive not found"}))
        return

    path = Path(staged)
    lower = filename.lower()
    rows: list[list[str]] = []
    total_entries = 0
    total_uncompressed = 0
    archive_kind = "unknown"

    try:
        if zipfile.is_zipfile(path):
            archive_kind = "zip"
            with zipfile.ZipFile(path, "r") as zf:
                infos = zf.infolist()
                total_entries = len(infos)
                for info in infos:
                    total_uncompressed += info.file_size
                    if len(rows) < MAX_ENTRIES:
                        dt = datetime.datetime(*info.date_time).isoformat(sep=" ") if info.date_time else ""
                        kind = "dir" if info.is_dir() else "file"
                        rows.append([info.filename, kind, str(info.file_size), str(info.compress_size), dt])
        elif tarfile.is_tarfile(path):
            archive_kind = "tar"
            with tarfile.open(path, "r:*") as tf:
                members = tf.getmembers()
                total_entries = len(members)
                for member in members:
                    total_uncompressed += max(0, member.size)
                    if len(rows) < MAX_ENTRIES:
                        dt = datetime.datetime.fromtimestamp(member.mtime, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                        kind = "dir" if member.isdir() else "symlink" if member.issym() else "file"
                        rows.append([member.name, kind, str(member.size), "—", dt])
        elif lower.endswith(".gz"):
            archive_kind = "gzip"
            with gzip.open(path, "rb") as gz:
                sample = gz.read(65536)
            text = sample.decode("utf-8", errors="replace")
            blocks = [
                {"kind": "key_value", "title": "Gzip metadata", "items": [{"key": "Filename", "value": filename, "mono": True}, {"key": "Compressed bytes", "value": str(path.stat().st_size)}]},
                {"kind": "code", "title": "Decompressed head", "text": text, "truncated": len(sample) == 65536},
            ]
            print(json.dumps({"ok": True, "summary": f"gzip ({len(sample)} B sampled)", "truncated": len(sample) == 65536, "blocks": blocks}))
            return
        else:
            print(json.dumps({
                "ok": True,
                "summary": "Unrecognized archive format",
                "truncated": False,
                "blocks": [{"kind": "notice", "tone": "warn", "message": f"{filename} is not a recognized ZIP, TAR, or GZIP archive."}],
            }))
            return
    except Exception as exc:
        print(json.dumps({"ok": False, "error_code": "archive_error", "message": f"could not inspect archive: {exc}"}))
        return

    truncated = total_entries > MAX_ENTRIES
    blocks = [
        {
            "kind": "metrics",
            "title": "Archive summary",
            "items": [
                {"label": "Format", "value": archive_kind.upper(), "tone": "neutral"},
                {"label": "Entries", "value": str(total_entries), "tone": "neutral"},
                {"label": "Uncompressed", "value": f"{total_uncompressed} B", "tone": "neutral"},
            ],
        },
        {
            "kind": "table",
            "title": f"Contents of {filename}",
            "columns": ["Path", "Type", "Size (B)", "Compressed (B)", "Modified"],
            "rows": rows,
            "truncated": truncated,
            "total_rows": total_entries,
        },
    ]
    print(json.dumps({"ok": True, "summary": f"{archive_kind} · {total_entries} entries", "truncated": truncated, "blocks": blocks}))


if __name__ == "__main__":
    main()
