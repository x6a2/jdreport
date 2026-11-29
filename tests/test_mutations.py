"""Mutation tests: switch one check off, watch exactly that one change.

A check that cannot be disabled is indistinguishable from a check that never
fires.  Here every rule id is disabled in turn and the run is compared to the
baseline.  Two things must hold:

1. the disabled finding disappears and nothing else in ``checks`` does;
2. the numbers do not move -- findings report, they do not repair.  The one
   place this is subtle is the overlap day and the deleted rows: those are
   removed by the pipeline itself, not by the check, so disabling the finding
   must not bring the rows back.
"""

from __future__ import annotations

import pytest

from conftest import run_pipeline


def rule_ids() -> list[str]:
    from jdreport.checks.rules import rule_ids as ids

    return ids()


def test_rule_registry_is_non_empty() -> None:
    ids = rule_ids()
    assert len(ids) == len(set(ids))
    assert {"trap.encrypted_file", "trap.dup_day_across_files", "privacy.pii_column"} <= set(ids)


@pytest.mark.parametrize("rule_id", rule_ids())
def test_disabling_a_rule_removes_only_that_finding(tmp_path, baseline, rule_id: str) -> None:
    result = run_pipeline(tmp_path / "mutated", disable=(rule_id,), dry_run=True)

    baseline_ids = [check.id for check in baseline.checks]
    if rule_id not in baseline_ids:
        # A rule that finds nothing on a clean fixture has nothing to switch
        # off; test_checks.py drives those rules with synthetic defects.
        pytest.skip(f"{rule_id} does not fire on the clean fixture")
    mutated_ids = [check.id for check in result.checks]
    assert rule_id not in mutated_ids
    assert [identifier for identifier in baseline_ids if identifier != rule_id] == mutated_ids


@pytest.mark.parametrize("rule_id", rule_ids())
def test_findings_do_not_change_the_numbers(tmp_path, baseline, rule_id: str) -> None:
    result = run_pipeline(tmp_path / "mutated", disable=(rule_id,), dry_run=True)
    assert result.facts["metrics"] == baseline.facts["metrics"]
    assert result.facts["series"] == baseline.facts["series"]
    assert result.facts["dimensions"] == baseline.facts["dimensions"]


def test_disabling_everything_still_produces_facts(tmp_path, baseline) -> None:
    result = run_pipeline(tmp_path / "all-off", disable=tuple(rule_ids()), dry_run=True)
    assert result.checks == []
    assert result.facts["metrics"] == baseline.facts["metrics"]
    assert all(item.ok for item in result.invariants)


def test_unknown_rule_is_ignored(tmp_path) -> None:
    result = run_pipeline(tmp_path / "unknown", disable=("trap.does_not_exist",), dry_run=True)
    assert result.checks
