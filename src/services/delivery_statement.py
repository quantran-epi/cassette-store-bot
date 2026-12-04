"""Parse VNPost COD statement files (.xls/.xlsx) into tracking codes.

VNPost statement column 0 is "Số hiệu bưu gửi" (tracking code). The file carries
customer names/addresses, so it is parsed from memory and never written to disk.
"""

import io
import re
from collections.abc import Iterable, Sequence

CODE_HEADER = "số hiệu bưu gửi"
CODE_RE = re.compile(r"\b[A-Z]{2}\d{8,14}[A-Z]{0,3}\b")


def _norm(value: object) -> str:
    return " ".join(str(value or "").split()).casefold()


def _cell_text(value: object) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value or "").strip()


def extract_tracking_codes(rows: Iterable[Sequence[object]]) -> list[str]:
    """Return unique tracking codes found in a statement's rows.

    Locates the "Số hiệu bưu gửi" header; without a header it scans every cell for
    a VNPost-shaped code. Unrecognised values are dropped rather than guessed.
    """
    rows = [list(r) for r in rows]
    col: int | None = None
    start = 0
    for idx, row in enumerate(rows):
        for c, cell in enumerate(row):
            if _norm(cell) == CODE_HEADER:
                col, start = c, idx + 1
                break
        if col is not None:
            break

    codes: list[str] = []
    seen: set[str] = set()
    for row in rows[start:]:
        cells = [_cell_text(row[col])] if col is not None and col < len(row) else [
            _cell_text(v) for v in row
        ]
        for cell in cells:
            found = CODE_RE.search(cell.upper().replace(" ", ""))
            code = found.group(0) if found else ""
            if code and code not in seen:
                seen.add(code)
                codes.append(code)
    return codes


def parse_statement(content: bytes, file_name: str) -> list[str]:
    """Extract tracking codes from an uploaded .xls/.xlsx statement."""
    name = (file_name or "").lower()
    if name.endswith(".xlsx"):
        import openpyxl

        workbook = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        try:
            rows = []
            for sheet in workbook.worksheets:
                rows.extend(sheet.iter_rows(values_only=True))
        finally:
            workbook.close()
        return extract_tracking_codes(rows)

    if name.endswith(".xls"):
        import xlrd

        book = xlrd.open_workbook(file_contents=content)
        rows = []
        for sheet in book.sheets():
            for r in range(sheet.nrows):
                rows.append([sheet.cell_value(r, c) for c in range(sheet.ncols)])
        return extract_tracking_codes(rows)

    raise ValueError("Chỉ nhận file .xls hoặc .xlsx")
