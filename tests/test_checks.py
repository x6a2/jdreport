"""Checks that must stay quiet on clean data are tested where they do fire.

Two after-sales rules -- orphans and duplicated service ids -- never fire on our
fixture, because the fixture is a tidy export.  The mutation test skips them for
that reason, so this file gives them the coverage they would otherwise lose: the
rules are driven with synthetic frames that contain exactly the defect.

The clean cases are asserted too.  A rule that fires on clean data would be
worse than a rule that never fires: it would teach the reader to ignore the QA
list.
"""

from __future__ import annotations

import pandas as pd
import pytest

from conftest import load_profile

from jdreport.checks.engine import CheckContext
from jdreport.checks.rules.aftersales import duplicate_services, orphan_services
from jdreport.clean.dedup import DedupResult
from jdreport.mapping.profile import Profile
from jdreport.periods import Calendar, parse_periods


def _context(sales: pd.DataFrame, aftersales: pd.DataFrame) -> CheckContext:
    profile = Profile.load()
    periods = parse_periods(["P1=2026-09-24:2026-10-23"])
    return CheckContext(
        profile=profile,
        calendar=Calendar(profile),
        periods=periods,
        tables={},
        frames={"sales": sales, "aftersales": aftersales},
        dedup=DedupResult(frame=pd.DataFrame(), overlaps=[], dropped_rows=0),
    )


def _sales() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "order_id": ["O1", "O2"],
            "date": pd.to_datetime(["2026-10-01", "2026-10-02"]),
            "status": ["完成", "完成"],
        }
    )


def test_orphan_services_fires_on_an_unknown_order_id() -> None:
    aftersales = pd.DataFrame(
        {
            "service_id": ["AS001"],
            "order_id": ["O999"],
            "applied_at": pd.to_datetime(["2026-10-05"]),
        }
    )
    result = orphan_services(_context(_sales(), aftersales))
    assert result is not None
    assert result.id == "aftersales.orphan_services"
    assert result.action == "review"
    assert result.impact["rows"] == 1
    assert result.impact["orders"] == 1


def test_orphan_services_is_quiet_when_every_order_is_known() -> None:
    aftersales = pd.DataFrame(
        {
            "service_id": ["AS001"],
            "order_id": ["O1"],
            "applied_at": pd.to_datetime(["2026-10-05"]),
        }
    )
    assert orphan_services(_context(_sales(), aftersales)) is None


def test_duplicate_services_fires_on_a_repeated_service_id() -> None:
    aftersales = pd.DataFrame(
        {
            "service_id": ["AS001", "AS001"],
            "order_id": ["O1", "O1"],
            "applied_at": pd.to_datetime(["2026-10-05", "2026-10-05"]),
        }
    )
    result = duplicate_services(_context(_sales(), aftersales))
    assert result is not None
    assert result.id == "aftersales.duplicate_services"
    assert result.action == "drop"
    assert result.impact == {"rows": 2, "ids": 1}


def test_duplicate_services_is_quiet_on_unique_ids() -> None:
    aftersales = pd.DataFrame(
        {
            "service_id": ["AS001", "AS002"],
            "order_id": ["O1", "O2"],
            "applied_at": pd.to_datetime(["2026-10-05", "2026-10-06"]),
        }
    )
    assert duplicate_services(_context(_sales(), aftersales)) is None


@pytest.mark.parametrize("rule", [orphan_services, duplicate_services])
def test_rules_tolerate_an_empty_after_sales_frame(rule) -> None:
    assert rule(_context(_sales(), pd.DataFrame())) is None
