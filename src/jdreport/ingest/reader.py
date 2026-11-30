"""Read one file into raw rows, with a header that may not be on row 1.

Exports are messy in a specific way: a title or a merged banner sits above the
real column names, or the header row is missing a few cells.  So the header row
is *found* rather than assumed -- every one of the first
``ingest.header_probe_rows`` rows is scored by how many of its cells name a
known field, and the best row wins.  Ties go to the earliest row, because a
later signal row should not outrank a genuine header with the same score.

Nothing here interprets values.  ``list_price="412.00（系统计算中...）"`` stays a
string until ``clean/normalize.py`` gets to it; this module's only job is to
hand back rows plus an honest description of where they came from.
"""

from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .crypto import decrypt_bytes, obtain_password
from .sniff import SniffError, sniff_bytes

HEADER_FALLBACK_PREFIX = "unnamed"


class TableFormatError(Exception):
    """The file opened but does not contain a usable table."""


@dataclass
class RawTable:
    slot: str | None
    path: str
    filename: str
    fmt: str
    encoding: str | None
    encrypted: bool
    sha256: str
    bytes: int
    sheet: str | None
    sheets: list[str]
    header_row: int
    columns: list[str]
    rows: list[list[Any]]
    blank_rows_dropped: int = 0
    header_scores: list[tuple[int, int]] = field(default_factory=list)
    password_required: bool = False

    @property
    def n_rows(self) -> int:
        return len(self.rows)


def _norm_header(value: Any) -> str:
    if value is None:
        return ""
    text = str(value)
    # Full-width spaces and every other kind of whitespace are noise in headers.
    return "".join(text.split()).casefold()


def _dedupe_columns(names: list[str]) -> list[str]:
    """Blank headers get a stable placeholder; repeats get a numeric suffix."""
    out: list[str] = []
    seen: dict[str, int] = {}
    for index, name in enumerate(names):
        clean = name.strip()
        if not clean:
            clean = f"{HEADER_FALLBACK_PREFIX}_{index + 1}"
        if clean in seen:
            seen[clean] += 1
            clean = f"{clean}__{seen[clean]}"
        else:
            seen[clean] = 0
        out.append(clean)
    return out


def find_header(
    rows: list[list[Any]], aliases: set[str], probe_rows: int
) -> tuple[int, int, list[str], list[tuple[int, int]]]:
    """Return ``(row_index, score, column_names, all_scores)``."""
    scores: list[tuple[int, int]] = []
    best_index, best_score = 0, -1
    for index, row in enumerate(rows[:probe_rows]):
        names = [str(cell).strip() if cell is not None else "" for cell in row]
        score = sum(1 for name in names if name and _norm_header(name) in aliases)
        scores.append((index, score))
        if score > best_score:
            best_index, best_score = index, score
    names = [str(cell).strip() if cell is not None else "" for cell in rows[best_index]]
    return best_index, best_score, _dedupe_columns(names), scores


def _preview(rows: list[list[Any]], limit: int = 3, width: int = 8) -> str:
    """First few rows as text, so a failure shows what the file really contains."""
    lines = []
    for row in rows[:limit]:
        cells = [str(cell).strip() for cell in row[:width] if cell is not None and str(cell).strip()]
        if cells:
            lines.append(" | ".join(cells))
    return " / ".join(lines) if lines else "(空)"


def _trim_trailing_empty(row: list[Any]) -> list[Any]:
    end = len(row)
    while end and (row[end - 1] is None or row[end - 1] == ""):
        end -= 1
    return row[:end]


def _rows_from_xlsx(
    data: bytes, sheet_index: int, max_columns: int
) -> tuple[str, list[str], list[list[Any]]]:
    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    sheets = list(workbook.sheetnames)
    if not sheets:
        raise TableFormatError("workbook has no sheets")
    if sheet_index >= len(sheets):
        raise TableFormatError(
            f"sheet index {sheet_index} out of range; workbook has {len(sheets)} sheet(s)"
        )
    sheet = workbook[sheets[sheet_index]]
    rows: list[list[Any]] = []
    for raw in sheet.iter_rows(values_only=True):
        rows.append(list(raw[:max_columns]) if max_columns else list(raw))
    workbook.close()
    return sheet.title, sheets, rows


def _rows_from_csv(text: str) -> tuple[list[list[Any]]]:
    # Sniff the delimiter on the first non-empty line: JD exports use commas,
    # but a "copy as text" round trip sometimes leaves tabs behind.
    sample = "\n".join(line for line in text.splitlines()[:5] if line.strip())
    delimiter = ","
    if sample:
        try:
            delimiter = csv.Sniffer().sniff(sample, delimiters=",\t;|").delimiter
        except csv.Error:
            delimiter = ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    return ([list(row) for row in reader],)


_CACHE: dict[tuple, RawTable] = {}
_CACHE_LIMIT = 12


def _cache_key(path: Path, slot: str | None, header_row: int | None, password: str | None) -> tuple:
    """Identity of one parsed table.

    The password is part of the identity, hashed: read the same file locked and
    then unlocked and the second call must not be served the failed attempt
    (nor the decrypted rows to a call that has no password).  The digest lives
    in memory only, next to the rows it opens.
    """
    stat = path.stat()
    secret = hashlib.sha256(password.encode("utf-8")).hexdigest() if password else ""
    return (str(path.resolve()), stat.st_mtime_ns, stat.st_size, slot, header_row, secret)


def read_table(
    path: str | Path,
    *,
    slot: str | None,
    aliases: list[str] | set[str],
    encodings: list[str],
    probe_rows: int = 5,
    sheet_index: int = 0,
    password: str | None = None,
    header_row: int | None = None,
) -> RawTable:
    path = Path(path)
    key = _cache_key(path, slot, header_row, password)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    sniffed = sniff_bytes(data, encodings)

    plain = data
    encrypted = sniffed.encrypted
    if encrypted:
        plain = decrypt_bytes(data, password or obtain_password(path))

    alias_set = {_norm_header(alias) for alias in aliases}

    if sniffed.fmt in ("xlsx", "xls"):
        if sniffed.fmt == "xls":
            raise TableFormatError(
                "legacy .xls is not supported yet; re-export as .xlsx (xlrd is in the "
                "dependency list, the reader is not)"
            )
        import io as _io

        from openpyxl import load_workbook

        workbook = load_workbook(_io.BytesIO(plain), read_only=True, data_only=True)
        sheets = list(workbook.sheetnames)
        # A JD workbook can open on a cover sheet ("订单明细信息") and keep the table
        # on the next one; score every sheet and take the best header, not the first.
        best: tuple[int, int, list[list[Any]], str] | None = None
        order = [sheet_index] + [i for i in range(len(sheets)) if i != sheet_index]
        for position in order:
            if position >= len(sheets):
                continue
            worksheet = workbook[sheets[position]]
            # JD's exports often declare <dimension ref="A1"/> while holding thousands
            # of rows; in read-only mode openpyxl trusts that box and hands back one
            # row.  Drop the declared box and read what is really there.
            reset = getattr(worksheet, "reset_dimensions", None)
            if callable(reset):
                reset()
            candidate = [list(raw) for raw in worksheet.iter_rows(values_only=True)]
            if not candidate:
                continue
            index, candidate_score, _names, _scores = find_header(candidate, alias_set, probe_rows)
            if best is None or candidate_score > best[1]:
                best = (position, candidate_score, candidate, sheets[position])
            if candidate_score > 0 and position == sheet_index:
                break  # the configured sheet is good enough; keep its row numbers
        workbook.close()
        if best is None:
            raise TableFormatError("workbook has no sheets with rows")
        chosen, score_probe, rows, sheet = best
        sheet_index = chosen
        if score_probe <= 0 and header_row is None:
            raise TableFormatError(
                f"no row in the first {probe_rows} of any sheet "
                f"({', '.join(sheets)}) looks like a header for this slot. 文件开头是：{_preview(rows)}"
            )
        header_index, score, columns, scores = find_header(rows, alias_set, probe_rows)
    else:
        assert sniffed.encoding is not None
        rows = _rows_from_csv(plain.decode(sniffed.encoding))[0]
        sheet, sheets = None, []

    if not rows:
        raise TableFormatError("file contains no rows")

    if header_row:
        # A user picked the row on screen 2; trust it, but still dedupe the names.
        header_index = int(header_row) - 1
        if not 0 <= header_index < len(rows):
            raise TableFormatError(f"header row {header_row} is outside the sheet")
        columns = _dedupe_columns([str(cell).strip() if cell is not None else "" for cell in rows[header_index]])
        score, scores = len(columns), []
    else:
        header_index, score, columns, scores = find_header(rows, alias_set, probe_rows)
    if score <= 0:
        preview = _preview(rows)
        raise TableFormatError(
            "no row in the first "
            f"{probe_rows} looks like a header for this slot: none of its cells match a "
            f"known column name. 文件开头是：{preview}"
        )

    body: list[list[Any]] = []
    blank = 0
    for raw in rows[header_index + 1 :]:
        trimmed = _trim_trailing_empty(list(raw))
        if not trimmed:
            blank += 1
            continue
        row = [None] * len(columns)
        for index, value in enumerate(trimmed[: len(columns)]):
            row[index] = value
        body.append(row)

    table = RawTable(
        slot=slot,
        path=str(path),
        filename=path.name,
        fmt=sniffed.fmt,
        encoding=sniffed.encoding,
        encrypted=encrypted,
        sha256=digest,
        bytes=len(data),
        sheet=sheet,
        sheets=sheets,
        header_row=header_index + 1,
        columns=columns,
        rows=body,
        blank_rows_dropped=blank,
        header_scores=scores,
    )
    if len(_CACHE) >= _CACHE_LIMIT:
        _CACHE.clear()
    _CACHE[key] = table
    return table


def clear_cache() -> None:
    """Drop parsed tables (tests, and any caller that replaces a file in place)."""
    _CACHE.clear()


__all__ = [
    "HEADER_FALLBACK_PREFIX",
    "RawTable",
    "SniffError",
    "TableFormatError",
    "clear_cache",
    "find_header",
    "read_table",
]
