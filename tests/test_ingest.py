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


# --- dimensions from titles that were not written for us -------------------------

_YD_TITLES = [
    "Yswen适用Nebulanova16SE手机壳【石墨黑】细圈磁吸*自带镜头膜 Nebula nova 16 SE",
    "Yswen适用Nebula16手机壳镜头全包防摔*自带镜头膜 Nebula 16 Pro",
    "简约纯色适用Aster X80ProMax手机壳*自带镜头膜 Aster X80ProMax",
    "高级感男女ins简约设计 NebulaAir 星空白 无边框*镜头全包",
]


def test_variant_comes_from_the_repeated_tail_of_the_title():
    from jdreport.metrics.structure import _self_repeat

    assert _self_repeat(_YD_TITLES[0]) == "Nebula nova 16 SE"
    assert _self_repeat("Aster X80ProMax 手机壳 Aster X80ProMax") == "Aster X80ProMax"


def test_variant_falls_back_to_the_title_tail_without_a_repeat():
    from jdreport.metrics.structure import _tail_model

    assert _tail_model("…磨砂*自带镜头膜 Aurora X500 Pro") == "Aurora X500 Pro"
    # 没有一个数字的尾巴不是机型
    assert _tail_model(_YD_TITLES[3]) is None


def test_a_trim_level_is_not_a_model():
    from jdreport.metrics.structure import _self_repeat, _tail_model

    assert _self_repeat("… Pro Max 手机壳* Nebula Pro Max") is None
    assert _tail_model("…* Nebula Pro Max") is None


def test_brand_is_the_leading_latin_word():
    from jdreport.metrics.structure import _brand_of

    config = {
        "extract": {"kind": "dictionary", "entries": {"Lumen": ["Lumen"]}, "token": 0},
        "fallback_extract": {"kind": "first_token"},
        "fallback": "其他",
    }
    assert _brand_of(_YD_TITLES[0], config) == "Yswen"
    assert _brand_of("Lumen 净水器滤芯", config) == "Lumen"
    assert _brand_of("纯中文标题没有品牌", config) == "其他"


def test_no_after_sales_export_is_null_not_zero():
    from jdreport.bundle.writer import _aftersales_for
    from jdreport.metrics.core import PeriodData

    class _Bundle:
        aftersales = None

    import pandas as pd

    period = PeriodData(period=None, lines=pd.DataFrame(), orders=pd.DataFrame())
    block = _aftersales_for(_Bundle(), period, estimated=False)
    assert block["_reason"].startswith("no after-sales export")
    assert "as_rate" not in block
