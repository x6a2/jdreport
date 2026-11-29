"""Turn a resolved raw table into a frame with canonical column names.

This is the seam between "what the export called it" and "what the pipeline
calls it".  Extraction does exactly one thing beyond renaming: it stacks
several files of the same slot, tagging each row with the file it came from so
that every later step can say *where* a number came from.

No parsing, no arithmetic, no dropping.  Values stay exactly as read -- strings
that look like money are still strings here, because cleaning is a separate,
visible, reportable step (see ``clean/normalize.py``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import pandas as pd

from ..ingest.reader import RawTable
from .profile import Profile, Resolution

SOURCE_FILE = "__source_file"
SOURCE_ROW = "__source_row"


@dataclass
class ExtractedTable:
    slot: str
    table: RawTable
    resolution: Resolution
    frame: pd.DataFrame
    unmapped_columns: tuple[str, ...] = field(default_factory=tuple)

    @property
    def filename(self) -> str:
        return self.table.filename

    @property
    def n_rows(self) -> int:
        return len(self.frame)


def extract_table(table: RawTable, resolution: Resolution) -> ExtractedTable:
    """Project ``table.rows`` onto ``resolution.mapping``."""
    fields = list(resolution.mapping)
    indices = [resolution.mapping[name] for name in fields]
    data = {name: [row[index] for row in table.rows] for name, index in zip(fields, indices, strict=True)}
    frame = pd.DataFrame(data, columns=fields)
    frame[SOURCE_FILE] = table.filename
    frame[SOURCE_ROW] = range(2, 2 + len(frame))  # header row is row 1
    return ExtractedTable(
        slot=table.slot or "",
        table=table,
        resolution=resolution,
        frame=frame,
        unmapped_columns=resolution.unmapped_columns,
    )


def extract_slot(
    tables: Sequence[RawTable],
    profile: Profile,
    slot: str,
    column_overrides: Mapping[str, Mapping[str, str]] | None = None,
) -> list[ExtractedTable]:
    """Resolve every file, letting a per-file override win over the alias table."""
    overrides = column_overrides or {}
    out: list[ExtractedTable] = []
    for table in tables:
        resolution = profile.resolve_table(slot, table)
        patch = overrides.get(table.filename)
        if patch:
            resolution = resolution.with_overrides(table.columns, patch)
        out.append(extract_table(table, resolution))
    return out


def stack(tables: Sequence[ExtractedTable]) -> pd.DataFrame:
    """Concatenate extracted tables, keeping the source tags."""
    if not tables:
        return pd.DataFrame()
    return pd.concat([t.frame for t in tables], ignore_index=True)


def coverage_report(tables: Sequence[ExtractedTable]) -> list[dict[str, object]]:
    """Per file: which fields matched, which did not, which were ambiguous."""
    rows: list[dict[str, object]] = []
    for item in tables:
        resolution = item.resolution
        rows.append(
            {
                "file": item.filename,
                "slot": item.slot,
                "rows": item.n_rows,
                "header_row": item.table.header_row,
                "matched": len(resolution.mapping),
                "missing_required": list(resolution.missing_required),
                "unmapped_columns": list(resolution.unmapped_columns),
                "duplicates": {k: list(v) for k, v in resolution.duplicates.items()},
                "via_alias": resolution.names(),
            }
        )
    return rows


__all__ = [
    "SOURCE_FILE",
    "SOURCE_ROW",
    "ExtractedTable",
    "coverage_report",
    "extract_slot",
    "extract_table",
    "stack",
]
