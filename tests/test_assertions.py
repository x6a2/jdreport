"""Profile assertions: declared rules, and the rows that broke them."""

from __future__ import annotations

import pandas as pd
import pytest

from jdreport.checks.rules.assertions import (
    SAMPLES,
    Assertion,
    evaluate,
    parse_assertions,
)
from jdreport.mapping.profile import Profile


def _frame(**overrides) -> pd.DataFrame:
    data = {
        "order_id": ["A1", "A2", "A3", "A4"],
        "order_amount": [100.0, 200.0, -5.0, 50.0],
        "qty": [1, 2, 1, 1],
        "list_price": [10.0, None, 20.0, 30.0],
        "status": ["completed", "completed", "refunded?", "cancelled"],
        "service_id": ["S1", "S2", "S2", "S3"],
    }
    data.update(overrides)
    return pd.DataFrame(data)


def _rule(rule: str, field: str, value=None, **kwargs) -> Assertion:
    return Assertion(
        id=f"assert.{field}",
        rule=rule,
        level="warn",
        action="note",
        field=field,
        value=value,
        **kwargs,
    )


def test_the_profile_ships_rules_that_parse() -> None:
    assertions = parse_assertions(Profile.load())
    assert len(assertions) >= 5
    ids = {item.id for item in assertions}
    assert "assert.order_amount_non_negative" in ids
    assert all(item.field for item in assertions)


def test_an_unknown_rule_name_fails_at_load_time() -> None:
    profile = Profile.load()
    patched = profile.with_patch(
        {"assertions": [{"id": "x", "rule": "looks_fine", "field": "order_amount"}]}
    )
    with pytest.raises(ValueError, match="unknown rule"):
        parse_assertions(patched)


def test_a_rule_without_a_field_is_rejected() -> None:
    patched = Profile.load().with_patch({"assertions": [{"id": "x", "rule": "not_null"}]})
    with pytest.raises(ValueError, match="needs a field"):
        parse_assertions(patched)


def test_negative_amounts_are_reported_with_samples() -> None:
    [result] = evaluate([_rule("min", "order_amount", 0)], {"sales": _frame()})
    assert result.id == "assert.order_amount"
    assert result.impact["below"] == 1
    assert result.details["samples"][0]["order_id"] == "A3"
    assert result.details["samples"][0]["value"] == "-5.0"


def test_allowed_values_name_the_offender() -> None:
    [result] = evaluate(
        [_rule("allowed", "status", ["completed", "cancelled"])], {"sales": _frame()}
    )
    assert result.impact["unexpected"] == 1
    assert result.details["samples"][0]["value"] == "refunded?"


def test_duplicates_keep_both_rows() -> None:
    [result] = evaluate(
        [_rule("unique", "service_id", slot="aftersales")], {"aftersales": _frame()}
    )
    assert result.impact["duplicated_rows"] == 2


def test_a_null_share_limit_only_fires_above_the_limit() -> None:
    assert evaluate([_rule("max_null_share", "list_price", 0.5)], {"sales": _frame()}) == []
    [result] = evaluate([_rule("max_null_share", "list_price", 0.1)], {"sales": _frame()})
    assert result.impact["blank_rows"] == 1
    assert result.impact["blank_share"] == 0.25


def test_a_between_rule_reports_both_sides() -> None:
    frame = _frame(qty=[0, 2, 1000, 1])
    [result] = evaluate([_rule("between", "qty", [1, 999])], {"sales": frame})
    assert result.impact["outside"] == 2
    assert {row["order_id"] for row in result.details["samples"]} == {"A1", "A3"}


def test_samples_stop_at_the_limit() -> None:
    rows = [{"order_id": f"A{index}", "order_amount": -1.0} for index in range(20)]
    frame = pd.DataFrame(rows)
    [result] = evaluate([_rule("min", "order_amount", 0)], {"sales": frame})
    assert result.impact["sample_rows"] == SAMPLES
    assert len(result.details["samples"]) == SAMPLES


def test_samples_never_carry_buyer_columns() -> None:
    frame = _frame(buyer_account=["a@example.com", "", "b@example.com", "c@example.com"])
    [result] = evaluate([_rule("not_null", "buyer_account")], {"sales": frame})
    assert result.impact["blank_rows"] == 1
    # The row is named, the buyer is not: an assertion report is evidence,
    # not a data export.
    assert result.details["samples"][0]["order_id"] == "A2"
    assert "value" not in result.details["samples"][0]


def test_a_missing_field_is_reported_not_ignored() -> None:
    [result] = evaluate([_rule("min", "gross_profit", 0)], {"sales": _frame()})
    assert result.impact == {"field_missing": True}
    assert "gross_profit" in result.message


def test_a_missing_slot_is_reported_once() -> None:
    rules = [
        _rule("not_null", "service_id", slot="aftersales"),
        _rule("unique", "service_id", slot="aftersales"),
    ]
    results = evaluate(rules, {"sales": _frame()})
    assert [item.id for item in results] == ["assert.slot.aftersales"]


def test_clean_data_is_quiet() -> None:
    frame = _frame(
        order_amount=[10.0, 20.0, 30.0, 40.0], status=["completed"] * 4, service_id=list("ABCD")
    )
    rules = [
        _rule("min", "order_amount", 0),
        _rule("allowed", "status", ["completed"]),
        _rule("unique", "service_id", slot="aftersales"),
    ]
    assert evaluate(rules, {"sales": frame, "aftersales": frame}) == []
