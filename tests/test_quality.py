"""Column quality and mix shift: the two panels borrowed from the profiling tools."""

from __future__ import annotations

import pandas as pd

from jdreport.metrics.quality import (
    DRIFT_MIN_SHARE,
    ID_FIELDS,
    column_profile,
    drift,
    mixture,
    worst_columns,
)


def _frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "order_id": ["A", "B", "C", "D", "E"],
            "status": ["completed", "completed", "cancelled", "completed", "completed"],
            "list_price": [199.0, None, 99.0, 99.0, None],
            "source": ["mobile", "mobile", "pc", None, "pc"],
        }
    )


def test_profile_counts_only_values_a_reader_can_use() -> None:
    rows = {
        row["field"]: row
        for row in column_profile(_frame(), ["order_id", "status", "list_price", "source"])
    }
    assert rows["status"]["share"] == 1.0
    assert rows["list_price"]["filled"] == 3
    assert rows["list_price"]["share"] == 0.6
    assert "blank_rows:2" in rows["list_price"]["notes"]
    # A blank string and a missing cell are the same thing to a reader.
    assert rows["source"]["filled"] == 4


def test_ids_get_no_frequency_table() -> None:
    rows = {row["field"]: row for row in column_profile(_frame(), ["order_id", "status"])}
    assert "order_id" in ID_FIELDS
    assert rows["order_id"]["top"] == []
    assert next(item["value"] for item in rows["status"]["top"]) == "completed"


def test_low_cardinality_fields_keep_their_values_in_order() -> None:
    rows = {row["field"]: row for row in column_profile(_frame(), ["status"])}
    top = rows["status"]["top"]
    assert top[0] == {"value": "completed", "count": 4}
    assert top[1] == {"value": "cancelled", "count": 1}


def test_single_value_is_called_out() -> None:
    frame = pd.DataFrame({"status": ["completed", "completed"], "order_id": ["A", "B"]})
    rows = {row["field"]: row for row in column_profile(frame, ["status"])}
    assert "single_value" in rows["status"]["notes"]


def test_worst_columns_skips_fields_that_are_fine() -> None:
    rows = column_profile(_frame(), ["order_id", "status", "list_price", "source"])
    ranked = [row["field"] for row in worst_columns(rows)]
    assert "list_price" in ranked
    assert "order_id" not in ranked  # complete and varied: no reason to bother a reader


def test_worst_columns_can_ask_for_everything() -> None:
    rows = column_profile(_frame(), ["order_id", "status", "list_price"])
    assert len(worst_columns(rows, concerns_only=False)) == 3


def test_mixture_reads_counts_as_shares() -> None:
    rows = column_profile(_frame(), ["status"])
    mix = mixture(rows, fields=("status",))
    assert abs(mix["status"]["completed"] - 0.8) < 1e-9


def test_drift_reports_only_moves_that_matter() -> None:
    previous = [
        {
            "field": "status",
            "filled": 10,
            "top": [{"value": "completed", "count": 8}, {"value": "cancelled", "count": 2}],
        }
    ]
    current = [{"field": "status", "filled": 10, "top": [{"value": "completed", "count": 10}]}]
    rows = drift(previous, current)
    # One fact, told once: the status that gained, not also the one that lost.
    assert [row["value"] for row in rows] == ["completed"]
    assert rows[0]["delta_pp"] == 20.0


def test_drift_stays_quiet_below_the_threshold() -> None:
    previous = [
        {
            "field": "source",
            "filled": 100,
            "top": [{"value": "mobile", "count": 70}, {"value": "pc", "count": 30}],
        }
    ]
    current = [
        {
            "field": "source",
            "filled": 100,
            "top": [{"value": "mobile", "count": 71}, {"value": "pc", "count": 29}],
        }
    ]
    assert drift(previous, current) == []
    assert DRIFT_MIN_SHARE == 0.02


def test_drift_is_sorted_by_size_of_move() -> None:
    previous = [
        {
            "field": "status",
            "filled": 100,
            "top": [{"value": "completed", "count": 90}, {"value": "cancelled", "count": 10}],
        },
        {
            "field": "source",
            "filled": 100,
            "top": [{"value": "mobile", "count": 60}, {"value": "pc", "count": 40}],
        },
    ]
    current = [
        {
            "field": "status",
            "filled": 100,
            "top": [{"value": "completed", "count": 70}, {"value": "cancelled", "count": 30}],
        },
        {
            "field": "source",
            "filled": 100,
            "top": [{"value": "mobile", "count": 50}, {"value": "pc", "count": 50}],
        },
    ]
    rows = drift(previous, current)
    assert rows[0]["field"] == "status"
    assert abs(rows[0]["delta_pp"]) >= abs(rows[1]["delta_pp"])
