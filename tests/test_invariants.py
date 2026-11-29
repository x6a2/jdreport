"""The seven invariants, checked independently of the code that produced them.

``metrics/invariants.py`` is the production check; this file re-derives the same
sums from the *published* facts with its own arithmetic.  If both agree, the
invariant is a statement about the data.  If only the module agrees with
itself, the module is wrong.
"""

from __future__ import annotations

import pytest

TOLERANCE = 0.01


def close(left: float, right: float) -> bool:
    return abs(float(left) - float(right)) <= TOLERANCE


def test_every_invariant_passes(baseline) -> None:
    failed = [item.id for item in baseline.invariants if not item.ok]
    assert failed == []


def test_all_seven_families_are_present(baseline) -> None:
    ids = {item.id for item in baseline.invariants}
    for family in ("inv.1.", "inv.2.", "inv.3.", "inv.4.", "inv.6.", "inv.7."):
        assert any(identifier.startswith(family) for identifier in ids), family
    assert "inv.5.line_allocation" in ids


def test_daily_sums_to_period_gmv(baseline) -> None:
    facts = baseline.facts
    for period in facts["periods"]:
        period_id = period["id"]
        gmv = facts["metrics"][period_id]["sales"]["gmv"]
        daily = facts["series"][period_id]["daily"]
        assert len(daily) == period["days"]
        assert close(sum(row["gmv"] for row in daily), gmv)


def test_segments_partition_the_window(baseline) -> None:
    facts = baseline.facts
    for period in facts["periods"]:
        period_id = period["id"]
        segments = facts["segments"][period_id]
        assert sum(segment["days"] for segment in segments) == period["days"]
        assert close(
            sum(segment["gmv"] for segment in segments),
            facts["metrics"][period_id]["sales"]["gmv"],
        )


def test_dimension_sums_match_gmv(baseline) -> None:
    facts = baseline.facts
    for period in facts["periods"]:
        period_id = period["id"]
        gmv = facts["metrics"][period_id]["sales"]["gmv"]
        for dimension in ("variant", "brand", "price_band"):
            rows = facts["dimensions"][period_id][dimension]
            assert rows, dimension
            assert close(sum(row["gmv"] for row in rows), gmv), dimension
            assert close(sum(row["gmv_share"] for row in rows), 1.0), dimension


def test_price_band_share_is_a_share(baseline) -> None:
    for period in baseline.facts["periods"]:
        rows = baseline.facts["dimensions"][period["id"]]["price_band"]
        for row in rows:
            assert 0.0 <= row["gmv_share"] <= 1.0


def test_no_nan_or_infinity_in_facts(baseline) -> None:
    from jdreport.metrics.invariants import scan_bad_floats

    assert scan_bad_floats(baseline.facts) == []


def test_null_metrics_carry_a_reason(baseline) -> None:
    facts = baseline.facts
    reasons = {entry["path"]: entry["reason"] for entry in facts["nulls"]}
    for path, reason in reasons.items():
        assert reason, f"{path} has an empty reason"


def test_line_allocation_reconciles() -> None:
    """Direct check on the frames: one order, many lines, exact cents."""
    import pandas as pd

    from jdreport.clean.normalize import allocate_lines, assert_line_allocation

    frame = pd.DataFrame(
        {
            "order_id": ["A", "A", "B", "C"],
            "sku_id": ["s1", "s2", "s1", "s3"],
            "list_price": [100.0, 33.33, None, 0.07],
            "qty": [1, 3, 2, 3],
            "order_amount": [199.99, 199.99, 66.66, 0.20],
            "is_deleted": [False] * 4,
        }
    )
    allocated = allocate_lines(frame)
    assert assert_line_allocation(allocated) == []
    for order, amount in (("A", 199.99), ("B", 66.66), ("C", 0.20)):
        total = allocated.loc[allocated["order_id"] == order, "line_gmv"].sum()
        assert round(float(total), 2) == amount


def test_tolerance_is_a_cent() -> None:
    assert TOLERANCE == 0.01


@pytest.mark.parametrize("period_id", ["P1", "P2"])
def test_aftersales_rates_have_denominators(baseline, period_id: str) -> None:
    aftersales = baseline.facts["aftersales"][period_id]
    for key, value in aftersales.items():
        if key.endswith("_rate") and isinstance(value, (int, float)):
            assert f"{key}_denominator" in aftersales, key


def test_variant_after_sales_rows_carry_their_own_denominator(baseline) -> None:
    for period in baseline.facts["periods"]:
        rows = baseline.facts["aftersales"][period["id"]]["variant_aft_rate"]
        for row in rows:
            assert row["orders"] > 0
            assert row["as_orders"] <= row["orders"]
            assert (row["as_rate"] is None) == (row["orders"] == 0)
