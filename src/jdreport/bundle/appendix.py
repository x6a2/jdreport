"""``appendix.xlsx`` -- every table from the report, plus the checks.

The workbook exists so a reader can re-add a column and see the invariant hold
for themselves.  It is built from ``facts.json`` only, and it is byte-stable:
a spreadsheet whose ``docProps/core.xml`` carries the wall clock would make
"two runs produce the same bundle" false, so the timestamp is pinned and the
ZIP entries get a fixed date, exactly as the fixture generator does.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

FIXED_STAMP = "2026-11-30T00:00:00Z"
_FIXED_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
_CORE_STAMP_RE = re.compile(rb"(<dcterms:(?:created|modified)[^>]*>)[^<]*(</dcterms:(?:created|modified)>)")
_HEADER_FILL = PatternFill("solid", fgColor="F1F3F5")
_NUMBER_FORMATS = {"money": "#,##0.00", "pct": "0.0%", "int": "0", "ratio": "0.0000"}


def _normalise_zip(data: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            payload = source.read(info.filename)
            if info.filename == "docProps/core.xml":
                payload = _CORE_STAMP_RE.sub(
                    lambda match: match.group(1) + FIXED_STAMP.encode() + match.group(2), payload
                )
            entry = zipfile.ZipInfo(info.filename, date_time=_FIXED_ZIP_DATE)
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o600 << 16
            target.writestr(entry, payload)
    return out.getvalue()


def _sheet_rows(
    sheet: Any, header: Sequence[str], rows: Iterable[Sequence[Any]], kinds: Sequence[str] | None = None
) -> None:
    sheet.append(list(header))
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.fill = _HEADER_FILL
        cell.alignment = Alignment(vertical="center")
    for row in rows:
        sheet.append(list(row))
    if kinds:
        for index, kind in enumerate(kinds, start=1):
            number_format = _NUMBER_FORMATS.get(kind)
            if not number_format:
                continue
            for unit in sheet.iter_cols(min_col=index, max_col=index, min_row=2):
                for cell in unit:
                    cell.number_format = number_format
    sheet.freeze_panes = "A2"
    for column in range(1, len(header) + 1):
        width = max(10, min(48, len(str(sheet.cell(row=1, column=column).value or "")) + 6))
        sheet.column_dimensions[get_column_letter(column)].width = width


def build_workbook(facts: Mapping[str, Any], manifest: Mapping[str, Any]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Overview"

    periods = list(facts.get("periods") or [])
    ids = [str(period["id"]) for period in periods]
    _prev, _cur = (ids[0], ids[-1]) if ids else ("", "")

    overview_rows = [
        ["schema_version", facts.get("schema_version")],
        ["profile_id", (facts.get("meta") or {}).get("profile_id")],
        ["tool_version", (facts.get("meta") or {}).get("tool_version")],
        ["facts_hash", manifest.get("facts_hash")],
        ["bundle_hash", manifest.get("bundle_hash")],
    ]
    for period in periods:
        overview_rows.append(
            [f"{period.get('id')}.window", f"{period.get('start')} .. {period.get('end')} ({period.get('days')} days)"]
        )
    _sheet_rows(sheet, ["key", "value"], overview_rows)
    sheet.column_dimensions["B"].width = 72

    sales = {ident: ((facts.get("metrics") or {}).get(ident) or {}).get("sales") or {} for ident in ids}
    structure = {ident: ((facts.get("metrics") or {}).get(ident) or {}).get("structure") or {} for ident in ids}

    sales_fields = sorted({key for values in sales.values() for key in values})
    rows = []
    for field in sales_fields:
        rows.append([field] + [sales[ident].get(field) for ident in ids])
    _sheet_rows(sheet_factory(workbook, "Sales"), ["metric", *ids], rows)

    structure_fields = sorted(
        {key for values in structure.values() for key in values if not isinstance(values.get(key), (list, dict))}
    )
    rows = [[field] + [structure[ident].get(field) for ident in ids] for field in structure_fields]
    _sheet_rows(sheet_factory(workbook, "Structure"), ["metric", *ids], rows)

    daily_fields = ["date", "gmv", "orders", "aov", "units", "promo"]
    for ident in ids:
        rows = [
            [day.get(field) for field in daily_fields]
            for day in ((facts.get("series") or {}).get(ident) or {}).get("daily") or []
        ]
        _sheet_rows(sheet_factory(workbook, f"Daily {ident}"), daily_fields, rows)

    for ident in ids:
        hourly = ((facts.get("series") or {}).get(ident) or {}).get("hourly") or []
        _sheet_rows(
            sheet_factory(workbook, f"Hourly {ident}"),
            ["hour", "gmv", "orders"],
            [[row.get("hour"), row.get("gmv"), row.get("orders")] for row in hourly],
        )
        weekday = ((facts.get("series") or {}).get(ident) or {}).get("weekday") or []
        _sheet_rows(
            sheet_factory(workbook, f"Weekday {ident}"),
            ["weekday", "label", "days", "gmv", "orders"],
            [[row.get("weekday"), row.get("label"), row.get("days"), row.get("gmv"), row.get("orders")] for row in weekday],
        )
        segments = (facts.get("segments") or {}).get(ident) or []
        _sheet_rows(
            sheet_factory(workbook, f"Segments {ident}"),
            ["id", "label", "start", "end", "days", "gmv", "gmv_daily", "orders", "units", "aov"],
            [
                [
                    row.get("id"),
                    row.get("label"),
                    row.get("start"),
                    row.get("end"),
                    row.get("days"),
                    row.get("gmv"),
                    row.get("gmv_daily"),
                    row.get("orders"),
                    row.get("units"),
                    row.get("aov"),
                ]
                for row in segments
            ],
        )

    for dimension, title in (("variant", "Variant"), ("brand", "Brand"), ("price_band", "PriceBand"), ("sku", "SKU")):
        rows = []
        for ident in ids:
            for row in (((facts.get("dimensions") or {}).get(ident) or {}).get(dimension) or []):
                rows.append(
                    [
                        ident,
                        row.get("key"),
                        row.get("label"),
                        row.get("variant"),
                        row.get("gmv"),
                        row.get("gmv_share"),
                        row.get("units"),
                        row.get("skus"),
                        row.get("orders"),
                        row.get("aov"),
                    ]
                )
        _sheet_rows(
            sheet_factory(workbook, title),
            ["period", "key", "label", "variant", "gmv", "gmv_share", "units", "skus", "orders", "aov"],
            rows,
        )

    aftersales_fields = sorted(
        {
            key
            for ident in ids
            for key, value in ((facts.get("aftersales") or {}).get(ident) or {}).items()
            if not isinstance(value, (list, dict))
        }
    )
    rows = [[field] + [((facts.get("aftersales") or {}).get(ident) or {}).get(field) for ident in ids] for field in aftersales_fields]
    _sheet_rows(sheet_factory(workbook, "AfterSales"), ["metric", *ids], rows)

    lag_rows = []
    for ident in ids:
        for row in ((facts.get("aftersales") or {}).get(ident) or {}).get("lag_days") or []:
            lag_rows.append([ident, row.get("bin"), row.get("services"), row.get("share")])
    _sheet_rows(sheet_factory(workbook, "Lag"), ["period", "bin", "services", "share"], lag_rows)

    reason_rows = []
    for ident in ids:
        for row in ((facts.get("aftersales") or {}).get(ident) or {}).get("reason_share") or []:
            reason_rows.append([ident, row.get("reason"), row.get("services"), row.get("share")])
    _sheet_rows(sheet_factory(workbook, "Reasons"), ["period", "reason", "services", "share"], reason_rows)

    column_rows = []
    for ident in ids:
        for slot in ("sales", "aftersales"):
            for row in ((facts.get("columns") or {}).get(ident) or {}).get(slot) or []:
                top = "; ".join(f"{item.get('value')}x{item.get('count')}" for item in row.get("top") or [])
                column_rows.append(
                    [
                        ident,
                        slot,
                        row.get("field"),
                        row.get("filled"),
                        row.get("total"),
                        row.get("share"),
                        row.get("distinct"),
                        top,
                        ", ".join(row.get("notes") or []),
                    ]
                )
    _sheet_rows(
        sheet_factory(workbook, "Columns"),
        ["period", "slot", "field", "filled", "total", "share", "distinct", "top_values", "notes"],
        column_rows,
    )

    check_rows = [
        [
            check.get("id"),
            check.get("level"),
            check.get("action"),
            check.get("message"),
            bool(check.get("confirmed_by_user")),
            check.get("confirmed_at"),
        ]
        for check in facts.get("checks") or []
    ]
    _sheet_rows(sheet_factory(workbook, "Checks"), ["id", "level", "action", "message", "confirmed", "confirmed_at"], check_rows)

    invariant_rows = [
        [item.get("id"), bool(item.get("ok")), item.get("detail")] for item in facts.get("invariants") or []
    ]
    _sheet_rows(sheet_factory(workbook, "Invariants"), ["id", "ok", "detail"], invariant_rows)
    sheet = workbook["Invariants"]
    sheet.column_dimensions["C"].width = 70

    buffer = io.BytesIO()
    workbook.save(buffer)
    return _normalise_zip(buffer.getvalue())


def sheet_factory(workbook: Workbook, title: str):
    return workbook.create_sheet(title=title)


def write_appendix(facts: Mapping[str, Any], manifest: Mapping[str, Any], path: Path) -> Path:
    path = Path(path)
    path.write_bytes(build_workbook(facts, manifest))
    return path


__all__ = ["build_workbook", "write_appendix"]
