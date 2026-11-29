"""The bundled font, and the doctor that says whether this machine can run.

The font check is not cosmetic: without a CJK family every chart label is a row
of boxes, and the failure happens on the *other* machine, the one you cannot
debug.  So the repository ships a subset and these tests hold it to a contract.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from jdreport import FONTS_DIR, fonts
from jdreport import doctor as doctor_mod

ROOT = Path(__file__).resolve().parents[1]


def test_a_bundled_font_exists_and_loads() -> None:
    path = fonts.bundled_font()
    assert path is not None, "assets/fonts must ship a CJK font (see tools/build_fonts.py)"
    assert path.stat().st_size > 1_000_000, "a subset this small cannot cover U+4E00-U+9FFF"

    from fontTools.ttLib import TTFont

    font = TTFont(str(path))
    family = font["name"].getDebugName(1)
    assert family, "the font must carry a family name"
    assert "Noto Sans" in family or "Source Han" in family


def test_the_font_covers_the_characters_a_report_actually_uses() -> None:
    from fontTools.ttLib import TTFont

    font = TTFont(str(fonts.bundled_font()))
    cmap = font.getBestCmap()
    # A SKU name, an after-sales reason, a chart label, and the numbers.
    for char in "净水器滤芯适配型金额占比售后退货商品质量问题，。0123456789%P":
        assert ord(char) in cmap, f"missing glyph for {char!r}"


def test_chart_family_prefers_the_bundled_font() -> None:
    info = fonts.describe()
    assert info["ok"] is True
    assert info["source"] == "bundled"
    assert info["family"] == "Noto Sans SC"


def test_the_font_manifest_matches_the_file() -> None:
    manifest = FONTS_DIR / "FONT.md"
    assert manifest.exists(), "regenerate with tools/build_fonts.py"
    text = manifest.read_text(encoding="utf-8")
    size_kb = round(fonts.bundled_font().stat().st_size / 1024)
    assert f"{size_kb} KB" in text, "FONT.md is stale: rebuild the font"


def test_doctor_reports_ok_on_a_working_install() -> None:
    report = doctor_mod.run()
    assert report.ok, [c.as_dict() for c in report.failed]
    ids = {check.id for check in report.checks}
    for required in ("python", "dependencies", "profile", "fonts", "port", "tempdir", "path"):
        assert required in ids
    # Every check must carry a detail worth printing; a bare "ok" is not a check.
    assert all(check.detail for check in report.checks)


def test_doctor_flags_a_too_long_path(tmp_path: Path) -> None:
    deep = tmp_path
    while len(str(deep)) < doctor_mod.MAX_PATH + 10:
        deep = deep / ("very-long-directory-name-" + "x" * 20)
    check = doctor_mod.check_cwd(deep)
    assert check.status == doctor_mod.FAIL
    assert "260" in (check.hint or "")


def test_doctor_cli_exits_zero_and_speaks_json() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "jdreport", "doctor", "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["tool_version"]
    assert any(item["id"] == "fonts" and item["status"] == "ok" for item in payload["checks"])


def test_doctor_port_check_can_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        port = busy.getsockname()[1]
        check = doctor_mod.check_port(port)
    assert check.status == doctor_mod.WARN
    assert str(port) in check.detail


def test_dependency_versions_come_from_distribution_metadata():
    """`msoffcrypto` has no `__version__`; its distribution (`msoffcrypto-tool`) does.

    A doctor that prints "msoffcrypto ?" cannot tell a user which version to
    report in an issue, which is the only thing the line is for.
    """
    from jdreport import doctor

    for name in ("msoffcrypto", "yaml"):
        version = doctor._module_version(name)
        assert version and version != "?", (name, version)
        assert version[0].isdigit(), (name, version)
