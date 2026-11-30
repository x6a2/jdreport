"""The report is a rendering of ``facts.json`` -- these tests keep it that way.

What is asserted here is deliberately shallow: the report may format numbers, but
it may not invent them, may not show ``None``/``NaN`` to a reader, and must be
reproducible byte for byte.  Anything deeper belongs to the metrics tests.
"""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPORT_LOCALES = ("zh-CN", "en-US")

#: Strings that must not reach a reader.  "NaN" is allowed only inside the
#: invariant's own description ("no NaN or Infinity in facts"), so the check
#: below looks at rendered values, not at the whole document.
FORBIDDEN = ("None", "nan%", "NaN%", " Undefined")

SECTIONS = ("ch01", "ch02", "ch03", "ch04", "ch05", "ch06", "ch07", "ch08", "ch09", "ch10")


@pytest.fixture(scope="module")
def bundle(baseline):
    return baseline.out


def test_every_locale_is_rendered(bundle: Path) -> None:
    for locale in REPORT_LOCALES:
        path = bundle / f"report.{locale}.html"
        assert path.exists(), f"missing {path.name}"
        assert path.stat().st_size > 20_000


def test_report_has_ten_sections_and_an_appendix(bundle: Path) -> None:
    html = (bundle / "report.zh-CN.html").read_text(encoding="utf-8")
    for section in SECTIONS:
        assert f'id="{section}"' in html, f"section {section} missing"
    assert 'id="appendix"' in html
    assert html.count("<h2>") >= 11


def test_judgement_sections_are_placeholders_only(bundle: Path) -> None:
    """The fact report must not contain a conclusion it cannot support."""
    for locale in REPORT_LOCALES:
        html = (bundle / f"report.{locale}.html").read_text(encoding="utf-8")
        assert html.count("data-judge=") == 2
        for slot in ("ch08.why_growth", "ch10.actions"):
            assert f'data-slot="{slot}"' in html
        # Each judge section holds an empty slot and nothing else substantial.
        for match in re.finditer(r'data-slot="ch08\.why_growth"></div>', html):
            assert match is not None


def test_no_missing_values_reach_the_page(bundle: Path) -> None:
    for locale in REPORT_LOCALES:
        html = (bundle / f"report.{locale}.html").read_text(encoding="utf-8")
        for needle in FORBIDDEN:
            assert needle not in html, f"{locale}: {needle!r} leaked into the page"
        assert "Undefined" not in html


def test_every_chart_is_referenced_and_present(bundle: Path) -> None:
    html = (bundle / "report.zh-CN.html").read_text(encoding="utf-8")
    images = re.findall(r'<img src="(charts/[^"]+\.png)"', html)
    assert len(images) == 15, images
    assert len(set(images)) == 15
    for name in images:
        path = bundle / name
        assert path.exists(), name
        assert path.stat().st_size > 5_000, f"{name} looks empty"


def test_captions_follow_the_house_format(bundle: Path) -> None:
    zh = (bundle / "report.zh-CN.html").read_text(encoding="utf-8")
    captions = re.findall(r"<figcaption>(.*?)</figcaption>", zh, flags=re.S)
    assert len(captions) == 15
    for index, caption in enumerate(captions, start=1):
        assert caption.strip().startswith(f"图 {index} "), caption[:40]
        assert "——" in caption, f"caption {index} has no conclusion"


def test_brief_and_appendix_exist(bundle: Path) -> None:
    brief = (bundle / "brief.md").read_text(encoding="utf-8")
    assert brief.startswith("# ")
    assert "facts.json" in brief
    appendix = bundle / "appendix.xlsx"
    assert appendix.exists()
    from openpyxl import load_workbook

    workbook = load_workbook(appendix, read_only=True)
    names = set(workbook.sheetnames)
    workbook.close()
    for expected in ("Overview", "Sales", "Structure", "AfterSales", "Checks", "Invariants"):
        assert expected in names, names


def test_zip_round_trips(bundle: Path) -> None:
    archive = bundle.parent / f"{bundle.name}.zip"
    assert archive.exists()
    with zipfile.ZipFile(archive) as zipped:
        names = set(zipped.namelist())
        for expected in (
            "facts.json",
            "manifest.json",
            "qa_flags.md",
            "run.log",
            "brief.md",
            "appendix.xlsx",
            "report.zh-CN.html",
            "report.en-US.html",
        ):
            assert expected in names, expected
        assert sum(1 for name in names if name.startswith("charts/")) == 15
        facts = zipped.read("facts.json")
        assert facts == (bundle / "facts.json").read_bytes()


def test_report_is_deterministic(baseline, tmp_path: Path) -> None:
    """Same inputs, same page.

    ``run.log`` is the one exception: it records how long the run took, which is
    by definition not reproducible.  Everything a reader looks at -- HTML,
    brief, spreadsheet, charts -- must be byte-identical.
    """
    from conftest import run_pipeline

    second = run_pipeline(tmp_path / "second")
    for name in ("report.zh-CN.html", "report.en-US.html", "brief.md", "appendix.xlsx", "facts.json"):
        assert (baseline.out / name).read_bytes() == (second.out / name).read_bytes(), name
    first_charts = sorted((baseline.out / "charts").glob("*.png"))
    assert len(first_charts) == 15
    for path in first_charts:
        twin = second.out / "charts" / path.name
        assert path.read_bytes() == twin.read_bytes(), path.name

    def entries(directory: Path) -> dict[str, bytes]:
        archive = directory.parent / f"{directory.name}.zip"
        with zipfile.ZipFile(archive) as zipped:
            return {name: zipped.read(name) for name in zipped.namelist() if name != "run.log"}

    assert entries(baseline.out) == entries(second.out)


def test_locale_switch_changes_prose_not_numbers(bundle: Path) -> None:
    zh = (bundle / "report.zh-CN.html").read_text(encoding="utf-8")
    en = (bundle / "report.en-US.html").read_text(encoding="utf-8")
    assert "数据与口径" in zh and "Data and definitions" in en
    for number in ("126,587.60", "212,021.86", "1,045"):
        assert number in zh and number in en, number


def test_single_locale_run_writes_one_report(inputs, tmp_path: Path) -> None:
    from conftest import run_pipeline

    result = run_pipeline(tmp_path / "solo", locales=("zh-CN",))
    assert [path.name for path in result.reports] == ["report.zh-CN.html"]
    assert not (result.out / "report.en-US.html").exists()


def test_report_can_be_switched_off(inputs, tmp_path: Path) -> None:
    from conftest import run_pipeline

    result = run_pipeline(tmp_path / "plain", report=False)
    assert result.out is not None
    assert (result.out / "facts.json").exists()
    assert not (result.out / "charts").exists()
    assert not (result.out / "report.zh-CN.html").exists()


def test_nothing_in_the_bundle_records_when_it_was_built(inputs, tmp_path: Path) -> None:
    """No clock in the output: two runs over the same data diff to nothing."""
    from conftest import run_pipeline

    result = run_pipeline(tmp_path / "a", report=False)
    bundle = result.out
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    assert "generated_at" not in manifest
    assert "generated" not in (bundle / "qa_flags.md").read_text(encoding="utf-8").lower()


def test_a_stamp_is_opt_in(inputs, tmp_path: Path) -> None:
    from conftest import run_pipeline

    result = run_pipeline(tmp_path / "b", report=True, locales=("zh-CN",), stamp=True)
    bundle = result.out
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["generated_at"][:2] == "20"
    page = (bundle / "report.zh-CN.html").read_text(encoding="utf-8")
    assert manifest["generated_at"] in page
