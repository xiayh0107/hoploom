"""Read-only previewer for Parquet, SQLite, and Jupyter Notebook (.ipynb) files."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from urllib.parse import quote

MAX_ROWS = 100
MAX_CELLS = 25


def _preview_ipynb(path: Path, filename: str) -> dict:
    doc = json.loads(path.read_text(encoding="utf-8"))
    cells = doc.get("cells") or []
    meta = doc.get("metadata") or {}
    kernel = (meta.get("kernelspec") or {}).get("display_name") or (meta.get("kernelspec") or {}).get("name") or "unknown"
    lang = (meta.get("language_info") or {}).get("name") or "python"
    code_count = sum(1 for c in cells if c.get("cell_type") == "code")
    md_count = sum(1 for c in cells if c.get("cell_type") == "markdown")

    blocks: list[dict] = [
        {
            "kind": "metrics",
            "title": filename,
            "items": [
                {"label": "Cells", "value": str(len(cells)), "tone": "neutral"},
                {"label": "Code", "value": str(code_count), "tone": "neutral"},
                {"label": "Markdown", "value": str(md_count), "tone": "neutral"},
                {"label": "Kernel", "value": str(kernel), "tone": "ok"},
            ],
        }
    ]
    truncated = len(cells) > MAX_CELLS
    for idx, cell in enumerate(cells[:MAX_CELLS], start=1):
        ctype = cell.get("cell_type", "raw")
        src = cell.get("source") or ""
        text = "".join(src) if isinstance(src, list) else str(src)
        if ctype == "markdown":
            blocks.append({"kind": "markdown", "title": f"Cell {idx} (markdown)", "text": text})
        else:
            blocks.append({"kind": "code", "title": f"Cell {idx} ({ctype})", "language": lang if ctype == "code" else "text", "text": text, "truncated": False})
    if truncated:
        blocks.append({"kind": "notice", "tone": "info", "message": f"Showing first {MAX_CELLS} of {len(cells)} notebook cells."})
    return {"ok": True, "summary": f"Notebook · {len(cells)} cells ({kernel})", "truncated": truncated, "blocks": blocks}


def _preview_sqlite(path: Path, filename: str) -> dict:
    uri = f"file:{quote(str(path.resolve()))}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True)
    try:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        summary_rows: list[list[str]] = []
        first_sample: tuple[str, list[str], list[list[str]], int] | None = None
        for table in tables[:50]:
            quoted = '"' + table.replace('"', '""') + '"'
            count = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
            cols = [row[1] for row in conn.execute(f"PRAGMA table_info({quoted})").fetchall()]
            summary_rows.append([table, str(count), ", ".join(cols[:12])])
            if first_sample is None:
                cur = conn.execute(f"SELECT * FROM {quoted} LIMIT {MAX_ROWS}")
                sample_rows = [["" if v is None else str(v) for v in row] for row in cur.fetchall()]
                first_sample = (table, cols, sample_rows, int(count))
    finally:
        conn.close()

    blocks: list[dict] = [
        {"kind": "metrics", "title": filename, "items": [{"label": "Tables", "value": str(len(tables)), "tone": "neutral"}]},
        {
            "kind": "table",
            "title": "SQLite tables",
            "columns": ["Table", "Rows", "Columns"],
            "rows": summary_rows,
            "truncated": len(tables) > 50,
            "total_rows": len(tables),
        },
    ]
    truncated = len(tables) > 50
    if first_sample is not None:
        tname, cols, srows, total = first_sample
        cut = total > MAX_ROWS
        truncated = truncated or cut
        blocks.append(
            {
                "kind": "table",
                "title": f"Sample from {tname}",
                "columns": cols,
                "rows": srows,
                "truncated": cut,
                "total_rows": total,
            }
        )
    return {"ok": True, "summary": f"SQLite · {len(tables)} table(s)", "truncated": truncated, "blocks": blocks}


def _preview_parquet(path: Path, filename: str) -> dict:
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(path)
    meta = pf.metadata
    schema = pf.schema_arrow
    schema_rows = [[field.name, str(field.type), "yes" if field.nullable else "no"] for field in schema]
    batch_iter = pf.iter_batches(batch_size=MAX_ROWS)
    first_batch = next(batch_iter, None)
    sample_cols = [field.name for field in schema[:24]]
    sample_rows: list[list[str]] = []
    if first_batch is not None:
        as_dict = first_batch.to_pydict()
        row_count = min(MAX_ROWS, first_batch.num_rows)
        for i in range(row_count):
            sample_rows.append(["" if as_dict[col][i] is None else str(as_dict[col][i]) for col in sample_cols])
    total_rows = int(meta.num_rows)
    truncated = total_rows > MAX_ROWS or len(schema) > 24
    blocks = [
        {
            "kind": "metrics",
            "title": filename,
            "items": [
                {"label": "Rows", "value": str(total_rows), "tone": "neutral"},
                {"label": "Columns", "value": str(meta.num_columns), "tone": "neutral"},
                {"label": "Row groups", "value": str(meta.num_row_groups), "tone": "neutral"},
            ],
        },
        {
            "kind": "table",
            "title": "Schema",
            "columns": ["Column", "Type", "Nullable"],
            "rows": schema_rows,
            "truncated": False,
            "total_rows": len(schema_rows),
        },
        {
            "kind": "table",
            "title": "Sample rows",
            "columns": sample_cols,
            "rows": sample_rows,
            "truncated": truncated,
            "total_rows": total_rows,
        },
    ]
    return {"ok": True, "summary": f"Parquet · {total_rows} rows × {meta.num_columns} cols", "truncated": truncated, "blocks": blocks}


def main() -> None:
    payload = json.loads(sys.stdin.read() or "{}")
    file_info = payload.get("file") or {}
    staged = file_info.get("staged_path")
    filename = str(file_info.get("filename") or "data")
    if not staged or not Path(staged).is_file():
        print(json.dumps({"ok": False, "error_code": "missing_file", "message": "staged file not found"}))
        return
    path = Path(staged)
    lower = filename.lower()
    try:
        if lower.endswith(".ipynb"):
            result = _preview_ipynb(path, filename)
        elif lower.endswith((".sqlite", ".sqlite3", ".db")):
            result = _preview_sqlite(path, filename)
        elif lower.endswith(".parquet"):
            result = _preview_parquet(path, filename)
        else:
            result = {
                "ok": True,
                "summary": "Unsupported data file",
                "truncated": False,
                "blocks": [{"kind": "notice", "tone": "warn", "message": f"Unsupported file extension for {filename}."}],
            }
    except Exception as exc:
        result = {"ok": False, "error_code": "preview_failed", "message": str(exc)}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
