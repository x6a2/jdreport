"""Reading a real shop export: cover sheets, deeper headers, JD file names."""

from __future__ import annotations

import io
from pathlib import Path

from openpyxl import Workbook

from jdreport.ingest.naming import filename_window
from jdreport.ingest.reader import read_table
from jdreport.mapping.profile import Profile

HEADER = ["订单号", "下单时间", "订单状态", "商品ID", "商品名称", "京东价", "订购数量", "订单金额"]


def _workbook(*, cover: bool, header_row: int = 4) -> bytes:
    """A workbook shaped like the shop's export: title, blank, note, then the header."""
    wb = Workbook()
    first = wb.active
    if cover:
        first.title = "说明"
        first.append(["订单明细信息"])
        first.append(["导出时间：2026-11-24 15:51"])
        sheet = wb.create_sheet("订单明细")
    else:
        first.title = "订单明细"
        sheet = first
    for _ in range(header_row - 1):
        sheet.append(["订单明细"] if sheet.max_row == 0 else [])
    sheet.append(HEADER)
    sheet.append(
        ["12345678901234567", "2026-10-01 10:00:00", "完成", "SKU-1", "Lumen 滤芯 适配 A1 型 标准版", 99, 2, 190.0]
    )
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _read(tmp_path: Path, data: bytes):
    path = tmp_path / "订单明细信息--2026-09-24-00-00-00-TO-2026-10-24-23-59-59--109999999999.xlsx"
    path.write_bytes(data)
    profile = Profile.load()
    return read_table(
        path,
        slot="sales",
        aliases=profile.aliases("sales"),
        encodings=list(profile.ingest.get("encodings") or ["utf-8"]),
        probe_rows=int(profile.ingest.get("header_probe_rows") or 12),
    )


def test_header_is_found_below_a_title_block(tmp_path: Path) -> None:
    table = _read(tmp_path, _workbook(cover=False))
    assert table.header_row == 4
    assert table.n_rows == 1
    assert "订单号" in table.columns


def test_a_cover_sheet_does_not_hide_the_data_sheet(tmp_path: Path) -> None:
    table = _read(tmp_path, _workbook(cover=True))
    assert table.sheet == "订单明细"
    assert table.header_row == 4
    assert table.n_rows == 1


def test_a_chosen_header_row_beats_detection(tmp_path: Path) -> None:
    path = tmp_path / "sales.xlsx"
    path.write_bytes(_workbook(cover=False))
    profile = Profile.load()
    table = read_table(
        path,
        slot="sales",
        aliases=profile.aliases("sales"),
        encodings=["utf-8"],
        header_row=4,
    )
    assert table.header_row == 4
    assert table.columns[0] == "订单号"


def test_no_header_anywhere_reports_what_the_file_starts_with(tmp_path: Path) -> None:
    path = tmp_path / "junk.xlsx"
    wb = Workbook()
    wb.active.append(["完全无关的内容"])
    wb.active.append(["还有一行"])
    wb.save(path)
    profile = Profile.load()
    try:
        read_table(path, slot="sales", aliases=profile.aliases("sales"), encodings=["utf-8"], probe_rows=12)
    except Exception as exc:  # TableFormatError
        message = str(exc)
        assert "文件开头是" in message or "looks like a header" in message
        assert "完全无关的内容" in message
    else:  # pragma: no cover - the point is that it fails
        raise AssertionError("a file with no header must not parse")


def test_jd_style_filenames_yield_the_window() -> None:
    assert filename_window("订单明细信息--2026-09-24-00-00-00-TO-2026-10-24-23-59-59--109999999999.xlsx") == (
        "2026-09-24",
        "2026-10-24",
    )
    assert filename_window("sales_2026-09-24_2026-10-24.xlsx") == ("2026-09-24", "2026-10-24")
    assert filename_window("2026-11-24-15-51-40--109999999998.xlsx") is None


def test_a_declared_dimension_of_a1_does_not_hide_the_rows(tmp_path: Path) -> None:
    """Some JD exports declare <dimension ref="A1"/> while holding thousands of rows.

    With read_only=True openpyxl trusts that declaration and yields a single cell,
    which made a perfectly good export look like a file with no header.
    """
    import re
    import zipfile

    wb = Workbook()
    sheet = wb.active
    sheet.title = "订单明细"
    sheet.append(HEADER)
    sheet.append(
        ["12345678901234567", "2026-10-01 10:00:00", "完成", "SKU-1", "Lumen 滤芯 适配 A1 型 标准版", 99, 2, 190.0]
    )
    buffer = io.BytesIO()
    wb.save(buffer)

    source = zipfile.ZipFile(io.BytesIO(buffer.getvalue()))
    narrowed = io.BytesIO()
    with zipfile.ZipFile(narrowed, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                data, count = re.subn(rb'<dimension ref="[^"]*"/>', b'<dimension ref="A1"/>', data)
                assert count == 1
            target.writestr(item, data)

    table = _read(tmp_path, narrowed.getvalue())
    assert table.header_row == 1
    assert table.n_rows == 1
    assert table.columns[0] == "订单号"
