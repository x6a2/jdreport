"""`jdreport peek` tells a user what an export contains, without a run."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import FIXTURE_PASSWORD, FIXTURES, ROOT
from jdreport import peek as peek_mod


def test_peek_reads_the_fixture_and_names_the_header_row() -> None:
    result = peek_mod.describe(FIXTURES / "sales_2026-10-24_2026-11-23.xlsx")
    assert result.ok, result.error
    assert result.header_row == 1
    assert result.rows == 1190
    assert result.sheet == "订单明细"
    mapped = {c.name: c.field for c in result.columns}
    assert mapped["订单号"] == "order_id"
    assert mapped["订单金额"] == "order_amount"
    assert result.missing == ()
    assert "客户姓名" in result.unmapped  # dropped as PII, and said so


def test_peek_finds_a_header_below_a_merged_banner() -> None:
    result = peek_mod.describe(
        FIXTURES / "aftersales_2026-10-24_2026-11-13.xlsx", slot="aftersales"
    )
    assert result.ok, result.error
    assert result.header_row == 2
    fields = {c.field for c in result.columns if c.field}
    assert {"service_id", "as_status", "expectation", "refund_amount"} <= fields


def test_peek_reports_fill_rates_not_just_column_names() -> None:
    result = peek_mod.describe(FIXTURES / "sales_2026-10-24_2026-11-23.xlsx")
    by_name = {c.name: c for c in result.columns}
    assert by_name["订单金额"].share == 1.0
    assert by_name["京东价"].share < 1.0  # the blank-price trap
    assert by_name["订单状态"].distinct < 10
    assert by_name["订单号"].distinct == 1175


def test_peek_without_the_password_says_so() -> None:
    result = peek_mod.describe(FIXTURES / "sales_2026-09-24_2026-10-24.xlsx")
    assert not result.ok
    assert result.error and "password" in result.error.lower()


def test_peek_with_the_password_reads_the_encrypted_file() -> None:
    result = peek_mod.describe(
        FIXTURES / "sales_2026-09-24_2026-10-24.xlsx", password=FIXTURE_PASSWORD
    )
    assert result.ok, result.error
    assert result.encrypted is True
    assert result.rows == 701


def test_peek_expands_a_directory() -> None:
    files = peek_mod.iter_paths([FIXTURES])
    names = {p.name for p in files}
    assert "sales_2026-10-24_2026-11-23.xlsx" in names
    assert "fixture_manifest.json" in names  # everything in the folder, untouched


def test_peek_text_and_json_agree() -> None:
    result = peek_mod.describe(FIXTURES / "sales_2026-10-24_2026-11-23.xlsx", preview_rows=2)
    text = peek_mod.format_text([result])
    assert "表头在第 1 行" in text
    assert "填充率" in text
    payload = json.loads(peek_mod.format_json([result]))
    assert payload[0]["columns"][0]["field"] == "order_id"
    assert payload[0]["rows"] == 1190


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "jdreport", "peek", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def test_cli_peek_exits_zero_on_a_good_file() -> None:
    done = _run(str(FIXTURES / "sales_2026-10-24_2026-11-23.xlsx"))
    assert done.returncode == 0, done.stderr
    assert "表头在第 1 行" in done.stdout


def test_cli_peek_json_is_machine_readable() -> None:
    done = _run(str(FIXTURES / "sales_2026-10-24_2026-11-23.xlsx"), "--json")
    assert done.returncode == 0, done.stderr
    payload = json.loads(done.stdout)
    assert payload[0]["ok"] is True
    assert payload[0]["header_row"] == 1


def test_cli_peek_exits_two_when_the_file_makes_no_sense(tmp_path: Path) -> None:
    junk = tmp_path / "notes.csv"
    junk.write_text("完全无关的内容\n随便写的\n", encoding="utf-8")
    done = _run(str(junk))
    assert done.returncode == 2
    assert "读不了" in done.stdout


def test_cli_peek_refuses_an_unknown_slot() -> None:
    done = _run(str(FIXTURES / "sales_2026-10-24_2026-11-23.xlsx"), "--slot", "orders")
    assert done.returncode == 2
    assert "unknown slot" in done.stderr


@pytest.mark.parametrize("name", ["sales_2026-10-24_2026-11-23.xlsx"])
def test_peek_writes_nothing(name: str, tmp_path: Path) -> None:
    before = {p.name for p in FIXTURES.iterdir()}
    peek_mod.describe(FIXTURES / name)
    assert {p.name for p in FIXTURES.iterdir()} == before


def test_a_declared_private_column_is_masked_even_in_the_sample() -> None:
    from jdreport.peek import describe

    result = describe(FIXTURES / "sales_2026-10-24_2026-11-23.xlsx", slot="sales")
    by_name = {column.name: column for column in result.columns}
    masked = [name for name in ("客户姓名", "客户地址", "联系电话") if name in by_name]
    assert masked, "the fixture should carry the declared PII columns"
    for name in masked:
        assert by_name[name].sample == "（隐私列，已隐去）"
        # The count is still reported: it is the value that stays hidden.
        assert by_name[name].filled > 0
