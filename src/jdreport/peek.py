"""Look at one export without running the pipeline.

The support loop this replaces: a user drops in an export, the run stops with
"no row in the first 12 looks like a header", and the only way to find out why
is to screenshot the file.  `peek` answers the four questions that explain
almost every such failure -- which sheet, which row is the header, which
columns were recognised, and how complete each column is -- in one screen of
text, on the user's own machine.

It is deliberately read-only: nothing is written and the password never leaves
the process (same rules as the pipeline, see D-35).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .ingest.reader import RawTable, TableFormatError, read_table
from .mapping.profile import Profile

__all__ = ["ColumnInfo", "PeekResult", "describe", "format_json", "format_text", "iter_paths"]

MAX_CELL = 28
MAX_PREVIEW_COLUMNS = 8


@dataclass(frozen=True)
class ColumnInfo:
    name: str
    field: str | None
    filled: int
    total: int
    distinct: int
    sample: str

    @property
    def share(self) -> float:
        return (self.filled / self.total) if self.total else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "field": self.field,
            "filled": self.filled,
            "total": self.total,
            "share": round(self.share, 4),
            "distinct": self.distinct,
            "sample": self.sample,
        }


@dataclass(frozen=True)
class PeekResult:
    path: Path
    slot: str
    ok: bool
    error: str | None = None
    fmt: str | None = None
    encoding: str | None = None
    encrypted: bool = False
    sheet: str | None = None
    sheets: tuple[str, ...] = ()
    header_row: int | None = None
    header_scores: tuple[int, ...] = ()
    rows: int = 0
    columns: tuple[ColumnInfo, ...] = ()
    unmapped: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    preview: tuple[tuple[str, ...], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "slot": self.slot,
            "ok": self.ok,
            "error": self.error,
            "format": self.fmt,
            "encoding": self.encoding,
            "encrypted": self.encrypted,
            "sheet": self.sheet,
            "sheets": list(self.sheets),
            "header_row": self.header_row,
            "header_scores": list(self.header_scores),
            "rows": self.rows,
            "columns": [c.as_dict() for c in self.columns],
            "unmapped_columns": list(self.unmapped),
            "missing_fields": list(self.missing),
            "preview": [list(r) for r in self.preview],
        }


def _cell(value: Any) -> str:
    text = "" if value is None else str(value).replace("\n", " ").strip()
    return text if len(text) <= MAX_CELL else text[: MAX_CELL - 1] + "…"


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _describe_columns(
    table: RawTable,
    field_of: dict[str, str],
    private: frozenset[str] = frozenset(),
) -> tuple[ColumnInfo, ...]:
    total = table.n_rows
    out: list[ColumnInfo] = []
    for index, name in enumerate(table.columns):
        values = [row[index] for row in table.rows]
        present = [v for v in values if v not in (None, "")]
        sample = "" if not present else _cell(present[0])
        if name in private:
            # peek is read-only, but its output ends up in terminals, tickets and
            # screenshots.  Showing a customer's phone number to prove a column
            # is full is not worth it (D-04).
            sample = "（隐私列，已隐去）"
        out.append(
            ColumnInfo(
                name=name,
                field=field_of.get(name),
                filled=len(present),
                total=total,
                distinct=len({str(v) for v in present}),
                sample=sample,
            )
        )
    return tuple(out)


def describe(
    path: Path,
    *,
    slot: str = "sales",
    profile: Profile | None = None,
    header_row: int | None = None,
    password: str | None = None,
    preview_rows: int = 3,
) -> PeekResult:
    """Read one file the way the pipeline would, and describe what it found."""
    profile = profile or Profile.load()
    ingest = profile.section("ingest") or {}
    encodings = tuple(ingest.get("encodings") or ("utf-8-sig", "utf-8", "gbk", "gb18030"))
    probe = int(ingest.get("header_probe_rows") or 12)
    try:
        table = read_table(
            Path(path),
            slot=slot,
            aliases=profile.aliases(slot),
            encodings=encodings,
            probe_rows=probe,
            header_row=header_row,
            password=password,
        )
    except TableFormatError as exc:
        return PeekResult(path=Path(path), slot=slot, ok=False, error=str(exc))
    except Exception as exc:
        return PeekResult(
            path=Path(path), slot=slot, ok=False, error=f"{type(exc).__name__}: {exc}"
        )

    resolution = profile.resolve_table(slot, table)
    field_of = {
        table.columns[index]: name
        for name, index in resolution.mapping.items()
        if index is not None and index < len(table.columns)
    }
    declared = set((profile.section("privacy", "drop_columns", default={}) or {}).get(slot) or [])
    columns = _describe_columns(table, field_of, frozenset(declared))
    rows = max(0, min(int(preview_rows), len(table.rows)))
    width = min(len(table.columns), MAX_PREVIEW_COLUMNS)
    preview = tuple(tuple(_cell(v) for v in row[:width]) for row in table.rows[:rows])
    return PeekResult(
        path=Path(path),
        slot=slot,
        ok=True,
        fmt=table.fmt,
        encoding=table.encoding,
        encrypted=table.encrypted,
        sheet=table.sheet,
        sheets=tuple(table.sheets or ()),
        header_row=table.header_row,
        header_scores=tuple(table.header_scores or ()),
        rows=table.n_rows,
        columns=columns,
        unmapped=tuple(resolution.unmapped_columns),
        missing=tuple(sorted(resolution.missing_required)),
        preview=preview,
    )


def _format_one(result: PeekResult, locale: str) -> str:
    zh = locale.startswith("zh")
    if not result.ok:
        label = "读不了" if zh else "cannot read"
        return f"{result.path.name}\n  {label}：{result.error}"

    lines = [result.path.name]
    seal = (
        ("加密" if result.encrypted else "未加密")
        if zh
        else ("encrypted" if result.encrypted else "plain")
    )
    encoding = result.encoding or ("—" if zh else "n/a")
    if zh:
        lines.append(f"  槽位 {result.slot} · 格式 {result.fmt} · 编码 {encoding} · {seal}")
        if result.sheets:
            lines.append(
                f"  工作表 {result.sheet}（共 {len(result.sheets)} 个：{', '.join(result.sheets)}）"
            )
        else:
            lines.append(f"  工作表 {result.sheet}")
        hits = [f"第{row + 1}行:{score}" for row, score in result.header_scores if score]
        misses = len(result.header_scores) - len(hits)
        tail = f"，其余 {misses} 行 0 分" if misses else ""
        lines.append(f"  表头在第 {result.header_row} 行（命中行 {'、'.join(hits)}{tail}）")
        lines.append(f"  数据 {result.rows} 行 × {len(result.columns)} 列")
        if result.missing:
            lines.append(f"  缺少必填字段：{', '.join(result.missing)}")
        if result.unmapped:
            shown = ", ".join(result.unmapped[:6])
            more = "" if len(result.unmapped) <= 6 else f" 等 {len(result.unmapped)} 列"
            lines.append(f"  未映射的列：{shown}{more}")
    else:
        lines.append(f"  slot {result.slot} · format {result.fmt} · encoding {encoding} · {seal}")
        if result.sheets:
            lines.append(
                f"  sheet {result.sheet} (of {len(result.sheets)}: {', '.join(result.sheets)})"
            )
        else:
            lines.append(f"  sheet {result.sheet}")
        hits = [f"row {row + 1}: {score}" for row, score in result.header_scores if score]
        misses = len(result.header_scores) - len(hits)
        tail = f", {misses} other rows scored 0" if misses else ""
        lines.append(f"  header on row {result.header_row} ({', '.join(hits)}{tail})")
        lines.append(f"  {result.rows} rows x {len(result.columns)} columns")
        if result.missing:
            lines.append(f"  missing required fields: {', '.join(result.missing)}")
        if result.unmapped:
            shown = ", ".join(result.unmapped[:6])
            more = "" if len(result.unmapped) <= 6 else f" and {len(result.unmapped) - 6} more"
            lines.append(f"  unmapped columns: {shown}{more}")

    name_head, field_head, share_head = (
        ("列名", "字段", "填充率") if zh else ("column", "field", "filled")
    )
    lines.append("")
    lines.append(
        f"  {name_head:<20} {field_head:<14} {share_head:>7} {'去重' if zh else 'distinct':>7}  {'样例' if zh else 'sample'}"
    )
    for column in result.columns:
        field = column.field or ("(未映射)" if zh else "(unmapped)")
        lines.append(
            f"  {_clip(column.name, 20):<20} {field:<14} {column.share:>6.1%} {column.distinct:>7}  {column.sample}"
        )
    if result.preview and result.preview[0]:
        lines.append("")
        lines.append(
            "  " + " | ".join(_clip(c.name, 12) for c in result.columns[: len(result.preview[0])])
        )
        for row in result.preview:
            lines.append("  " + " | ".join(row))
    lines.append("")
    if zh:
        lines.append("  提示：表头行不对可以 --header-row N；加密文件用 --password-env 读密码。")
    else:
        lines.append(
            "  Tip: --header-row N if the header is elsewhere; --password-env for encrypted files."
        )
    return "\n".join(lines)


def format_text(results: Sequence[PeekResult], locale: str = "zh-CN") -> str:
    return "\n\n".join(_format_one(r, locale) for r in results)


def format_json(results: Sequence[PeekResult]) -> str:
    return json.dumps([r.as_dict() for r in results], ensure_ascii=False, indent=2, sort_keys=True)


def iter_paths(paths: Iterable[Path]) -> list[Path]:
    """Expand a directory into the files inside it (one level, sorted)."""
    out: list[Path] = []
    for path in paths:
        path = Path(path)
        if path.is_dir():
            out.extend(sorted(p for p in path.iterdir() if p.is_file()))
        else:
            out.append(path)
    return out
