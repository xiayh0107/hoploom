"""Read-only previewer for PDF and Excel (.xlsx) documents."""

from __future__ import annotations

import json
import sys
from pathlib import Path

MAX_PDF_PAGES = 10
MAX_SHEET_ROWS = 200
MAX_SHEET_COLS = 24


def _preview_pdf(path: Path, filename: str) -> dict:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    total_pages = len(reader.pages)
    meta = reader.metadata or {}
    kv_items = [{"key": "Filename", "value": filename, "mono": True}, {"key": "Pages", "value": str(total_pages)}]
    for label, attr in (("Title", "/Title"), ("Author", "/Author"), ("Creator", "/Creator")):
        value = meta.get(attr)
        if value:
            kv_items.append({"key": label, "value": str(value)})

    blocks: list[dict] = [{"kind": "key_value", "title": "PDF metadata", "items": kv_items}]
    truncated = total_pages > MAX_PDF_PAGES
    for index, page in enumerate(reader.pages[:MAX_PDF_PAGES], start=1):
        text = (page.extract_text() or "").strip()
        blocks.append(
            {
                "kind": "code",
                "title": f"Page {index} of {total_pages}",
                "language": "text",
                "text": text or "(no extractable text on this page)",
                "truncated": False,
            }
        )
    if truncated:
        blocks.append({"kind": "notice", "tone": "info", "message": f"Showing text from the first {MAX_PDF_PAGES} of {total_pages} pages."})
    return {"ok": True, "summary": f"PDF · {total_pages} page(s)", "truncated": truncated, "blocks": blocks}


def _preview_xlsx(path: Path, filename: str) -> dict:
    import openpyxl

    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        sheet_names = list(wb.sheetnames)
        if not sheet_names:
            return {"ok": True, "summary": "Empty workbook", "truncated": False, "blocks": [{"kind": "notice", "tone": "info", "message": "Workbook contains no worksheets."}]}
        ws = wb[sheet_names[0]]
        raw_rows: list[list[str]] = []
        total_rows = 0
        for row in ws.iter_rows(values_only=True):
            total_rows += 1
            if len(raw_rows) <= MAX_SHEET_ROWS:
                raw_rows.append(["" if cell is None else str(cell) for cell in list(row)[:MAX_SHEET_COLS]])
    finally:
        wb.close()

    if raw_rows:
        columns = [cell or f"Col {i + 1}" for i, cell in enumerate(raw_rows[0])]
        data_rows = raw_rows[1:]
    else:
        columns, data_rows = [], []
    truncated = total_rows > MAX_SHEET_ROWS + 1
    blocks = [
        {
            "kind": "metrics",
            "title": filename,
            "items": [
                {"label": "Worksheets", "value": str(len(sheet_names)), "tone": "neutral"},
                {"label": "Active sheet", "value": sheet_names[0], "tone": "neutral"},
                {"label": "Rows", "value": str(max(0, total_rows - 1)), "tone": "neutral"},
            ],
        },
        {
            "kind": "table",
            "title": f"Worksheet: {sheet_names[0]}",
            "columns": columns,
            "rows": data_rows,
            "truncated": truncated,
            "total_rows": max(0, total_rows - 1),
        },
    ]
    return {"ok": True, "summary": f"XLSX · {len(sheet_names)} sheet(s)", "truncated": truncated, "blocks": blocks}


def main() -> None:
    payload = json.loads(sys.stdin.read() or "{}")
    file_info = payload.get("file") or {}
    staged = file_info.get("staged_path")
    filename = str(file_info.get("filename") or "document")
    if not staged or not Path(staged).is_file():
        print(json.dumps({"ok": False, "error_code": "missing_file", "message": "staged document not found"}))
        return
    path = Path(staged)
    lower = filename.lower()
    try:
        if lower.endswith(".pdf"):
            result = _preview_pdf(path, filename)
        elif lower.endswith(".xlsx"):
            result = _preview_xlsx(path, filename)
        else:
            result = {
                "ok": True,
                "summary": "Unsupported document format",
                "truncated": False,
                "blocks": [{"kind": "notice", "tone": "warn", "message": f"Unsupported document type for {filename}."}],
            }
    except Exception as exc:
        result = {"ok": False, "error_code": "preview_failed", "message": str(exc)}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
