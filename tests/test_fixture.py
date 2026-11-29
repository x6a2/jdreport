"""Contract tests for the committed fixtures.

The fixtures are generated, not hand-made: this module pins the properties the
pipeline relies on, so a regeneration that silently loses a trap fails here
rather than three modules later.
"""

from __future__ import annotations

import hashlib
import json
import re

import pytest

import make_fixture as mf
from conftest import FIXTURES, load_profile

MANIFEST_PATH = FIXTURES / "fixture_manifest.json"


@pytest.fixture(scope="module")
def manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def report() -> dict:
    """One verification pass, shared by every check-based test."""
    return mf.verify(FIXTURES)


def test_all_files_are_present(manifest: dict) -> None:
    for entry in manifest["files"]:
        path = FIXTURES / entry["name"]
        assert path.is_file(), f"missing fixture {entry['name']}"
        assert path.stat().st_size == entry["bytes"]


def test_committed_bytes_match_manifest(manifest: dict) -> None:
    """Guards against editing a fixture in place; regenerate instead."""
    for entry in manifest["files"]:
        digest = hashlib.sha256((FIXTURES / entry["name"]).read_bytes()).hexdigest()
        assert digest == entry["sha256"], f"{entry['name']} changed since generation"


def test_every_check_passes(report: dict) -> None:
    assert not report["failures"], [f["detail"] for f in report["failures"]]
    assert len(report["checks"]) >= 25


def test_all_trap_families_are_exercised(manifest: dict) -> None:
    """Losing a family would silently weaken every downstream test."""
    families = set(manifest["traps"])
    expected = {
        "trap.encrypted_file",
        "trap.header_offset",
        "trap.dup_day_across_files",
        "trap.multi_sku_amount_dup",
        "trap.numeric_with_text",
        "trap.deleted_status_prefix",
        "trap.aftersales_right_censor",
        "trap.comparability",
        "privacy.pii_column",
        "privacy.no_real_brand",
    }
    assert expected.issubset(families), sorted(expected - families)
    assert all(entry["ok"] for entry in manifest["traps"].values())


def test_fixture_is_small_enough_for_git(manifest: dict) -> None:
    total = sum(entry["bytes"] for entry in manifest["files"])
    assert total < 2 * 1024 * 1024, f"{total} bytes"


def test_volumes_are_in_the_designed_band(manifest: dict) -> None:
    for period in ("P1", "P2"):
        orders = manifest["stats"][period]["orders"]
        assert 600 <= orders <= 1200, (period, orders)


def test_periods_have_the_designed_shape(manifest: dict) -> None:
    periods = {p["id"]: p for p in manifest["periods"]}
    assert periods["P1"]["days"] == 30
    assert periods["P2"]["days"] == 31
    assert periods["P2"]["promo_days"] == 21
    assert periods["P1"]["promo_days"] == 0
    assert periods["P1"]["holiday_days"] == 7


def test_password_is_not_stored_in_the_bundle(manifest: dict) -> None:
    assert mf.PASSWORD not in MANIFEST_PATH.read_text(encoding="utf-8")
    assert mf.PASSWORD not in (FIXTURES / "FIXTURE.md").read_text(encoding="utf-8")
    assert "password" not in json.dumps(manifest["encryption"]).replace(
        "password_source", ""
    ), "only the *location* of the password may be recorded"


def test_encrypted_slot_needs_the_password() -> None:
    name = "sales_2026-09-24_2026-10-24.xlsx"
    raw = (FIXTURES / name).read_bytes()
    assert raw[:4].hex() == mf.ENCRYPTED_MAGIC
    assert raw[:2] == b"PK" or raw[:4].hex() == mf.ENCRYPTED_MAGIC
    plain = mf.decrypt_xlsx(raw, mf.PASSWORD)
    assert plain[:2] == b"PK"
    with pytest.raises(Exception):
        mf.decrypt_xlsx(raw, "wrong-password")


def test_encryption_is_byte_deterministic() -> None:
    plain = mf._xlsx_bytes("t", ["a"], [["x"]])
    first = mf.encrypt_xlsx(plain, mf.PASSWORD, seed=mf.SEED)
    second = mf.encrypt_xlsx(plain, mf.PASSWORD, seed=mf.SEED)
    assert first == second


def test_profile_extracts_the_three_variants(report: dict) -> None:
    assert report["profile"]["profile_id"] == "jd_default@1"
    assert report["profile"]["variants"] == ["A1", "A2 Pro", "X9"]


def test_profile_is_well_formed() -> None:
    profile = load_profile()
    # Aliases must be unique *within* a slot; the same word may legitimately
    # name a field in two different slots (订单号 exists in sales and after-sales).
    for slot in ("sales", "aftersales", "traffic"):
        aliases = [
            alias for spec in profile["fields"][slot].values() for alias in spec["aliases"]
        ]
        duplicates = {a for a in aliases if aliases.count(a) > 1}
        assert not duplicates, f"{slot}: alias bound to two fields: {sorted(duplicates)}"


def test_pii_is_confined_to_the_drop_columns() -> None:
    """The fixture must *contain* PII (to exercise redaction) but only in the four
    columns the profile drops — never in an id, product or status column.

    Phone and id-card patterns are digit-bounded so a 17-digit order id cannot
    masquerade as either one.
    """
    rows = mf._read_rows(FIXTURES / "sales_2026-10-24_2026-11-23.xlsx")
    header, body = rows[0], rows[1:]
    drop = set(load_profile()["privacy"]["drop_columns"]["sales"])
    patterns = [
        re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
        re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
        re.compile(r"(省|市|区|县|路|街)"),
    ]
    for row in body:
        for index, value in enumerate(row):
            name = header[index]
            if name in drop or value is None:
                continue
            text = str(value)
            for pattern in patterns:
                assert not pattern.search(text), f"PII-like value in {name!r}: {text!r}"

    # ... and the drop columns really do carry PII, otherwise this test proves nothing
    kept = [name for name in header if name in drop]
    assert kept == ["客户姓名", "客户地址", "联系电话", "虚拟号过期时间"]
    phone_col = header.index("联系电话")
    assert re.search(r"(?<!\d)1[3-9]\d{9}(?!\d)", str(body[0][phone_col]))
