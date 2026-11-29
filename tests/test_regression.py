"""The golden test: the fixture must produce exactly the numbers we published.

Two different failures are possible here and they mean different things:

* the golden comparison fails -- a number moved, and either the change is
  intended (regenerate the golden and review the diff) or it is a regression;
* the determinism check fails -- the same input produced two different bundles,
  which is worse, because no downstream comparison can be trusted at all.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import GOLDEN, run_pipeline

REL_TOLERANCE = 1e-6


def compare(expected, actual, path: str = "") -> list[str]:
    """Recursive comparison: floats to 1e-6 relative, everything else exactly."""
    problems: list[str] = []
    where = path or "<root>"

    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return [f"{where}: expected object, got {type(actual).__name__}"]
        for key in expected:
            if key not in actual:
                problems.append(f"{where}.{key}: missing")
            else:
                problems.extend(compare(expected[key], actual[key], f"{where}.{key}"))
        for key in actual:
            if key not in expected:
                problems.append(f"{where}.{key}: unexpected")
        return problems

    if isinstance(expected, list):
        if not isinstance(actual, list):
            return [f"{where}: expected list, got {type(actual).__name__}"]
        if len(expected) != len(actual):
            return [f"{where}: length {len(actual)} != expected {len(expected)}"]
        for index, (left, right) in enumerate(zip(expected, actual, strict=True)):
            problems.extend(compare(left, right, f"{where}[{index}]"))
        return problems

    if isinstance(expected, bool) or isinstance(actual, bool):
        if expected is not actual:
            problems.append(f"{where}: {actual!r} != expected {expected!r}")
        return problems

    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        if expected == actual:
            return []
        scale = max(1.0, abs(float(expected)))
        if abs(float(actual) - float(expected)) <= REL_TOLERANCE * scale:
            return []
        problems.append(f"{where}: {actual} != expected {expected}")
        return problems

    if expected != actual:
        problems.append(f"{where}: {actual!r} != expected {expected!r}")
    return problems


def test_facts_match_golden(baseline, golden) -> None:
    problems = compare(golden, baseline.facts)
    assert not problems, "\n".join(problems[:40])


def test_run_is_trustworthy(baseline) -> None:
    assert baseline.ok, [item.id for item in baseline.invariants if not item.ok]


def test_bundle_files_are_written(baseline) -> None:
    out = Path(baseline.out)
    for name in ("facts.json", "manifest.json", "qa_flags.md", "run.log"):
        path = out / name
        assert path.is_file(), f"missing {name}"
        assert path.stat().st_size > 0, f"empty {name}"

    facts = json.loads((out / "facts.json").read_text(encoding="utf-8"))
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert facts["schema_version"] == manifest["schema_version"] == "1.0"
    assert manifest["facts_hash"] == baseline.summary["facts_hash"]
    assert len(manifest["bundle_hash"]) == 64
    assert {source["slot"] for source in manifest["sources"]} >= {"sales", "aftersales"}
    assert all(source["sha256"] for source in manifest["sources"])


def test_bundle_is_deterministic(tmp_path) -> None:
    first = run_pipeline(tmp_path / "a")
    second = run_pipeline(tmp_path / "b")
    assert first.summary["facts_hash"] == second.summary["facts_hash"]
    left = (Path(first.out) / "facts.json").read_bytes()
    right = (Path(second.out) / "facts.json").read_bytes()
    assert left == right


def test_bundle_contains_no_pii(baseline) -> None:
    from jdreport.checks.rules.privacy import scan_bundle
    from jdreport.mapping.profile import Profile

    hits = scan_bundle(Path(baseline.out), Profile.load())
    assert hits == []


def test_bundle_scan_catches_a_leak(tmp_path) -> None:
    """The second gate must actually see PII when it is there."""
    from jdreport.checks.rules.privacy import scan_bundle
    from jdreport.mapping.profile import Profile

    # Built from parts so this test file does not itself look like leaked PII to
    # tools/check_repo.py (which scans the repository, not just the bundle).
    phone = "138" + "00138000"
    address = "示例省" + "示例市演示路8号"
    (tmp_path / "facts.json").write_text(
        json.dumps({"note": f"customer {phone}", "addr": address}),
        encoding="utf-8",
    )
    hits = scan_bundle(tmp_path, Profile.load())
    assert hits, "the scanner did not see a phone number in a json file"
    assert {hit["pattern"] for hit in hits} >= {"phone"}


def test_a_failed_scan_removes_the_bundle_it_wrote(tmp_path, monkeypatch) -> None:
    """No PII means no bundle: the unsafe files must not survive the exception."""
    import jdreport.pipeline as pipeline
    from jdreport.checks.rules import privacy

    real_scan = privacy.scan_bundle

    def fake_scan(directory, profile, targets=None):
        return [{"file": "facts.json", "pattern": "phone", "match": "1" + "38" + "0013" + "8000"}]

    monkeypatch.setattr(privacy, "scan_bundle", fake_scan)
    try:
        with pytest.raises(pipeline.PrivacyViolation):
            run_pipeline(tmp_path / "leaky")
    finally:
        monkeypatch.setattr(privacy, "scan_bundle", real_scan)

    leftovers = sorted(path.name for path in (tmp_path / "leaky").glob("*"))
    assert "facts.json" not in leftovers
    assert "manifest.json" not in leftovers


def test_golden_is_reproducible_by_the_tool() -> None:
    """The golden file must be exactly what ``make_golden.py`` would write."""
    import make_golden

    expected = GOLDEN.read_text(encoding="utf-8")
    assert expected.endswith("\n")
    payload = json.loads(expected)
    assert payload["schema_version"] == "1.0"
    assert len(payload["invariants"]) >= 7
    assert make_golden.serialise(payload) == expected


@pytest.mark.parametrize("period_id", ["P1", "P2"])
def test_period_headline_numbers(baseline, period_id: str) -> None:
    sales = baseline.facts["metrics"][period_id]["sales"]
    assert sales["orders"] > 0
    assert sales["gmv"] > 0
    assert 0 < sales["aov"] < 10_000
    assert sales["valid_orders"] <= sales["orders"]
