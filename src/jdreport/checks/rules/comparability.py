"""Comparability: are these two windows actually comparable?

Two periods of different length, one containing a seven-day holiday and the
other a three-week shopping festival, are not a controlled experiment.  The
point of this check is not to refuse the comparison -- it is to say, per
sub-check, *which* difference could move the numbers, so the report can put the
caveat next to the number instead of in a footnote.

Sub-checks (from ``comparability.sub_checks``):

* ``window_days`` -- 30 vs 31 days: absolute numbers cannot be compared, daily
  averages can.
* ``promo_days`` -- a window that is 68% promo is a different business.
* ``holiday_days`` -- statutory holidays change both demand and delivery.
* ``weekday_mix`` -- a window with five Saturdays is not the same as one with
  four.
"""

from __future__ import annotations

from typing import Any

from ...periods import weekday_counts
from ..engine import CheckContext, CheckResult


def _weekday_share(counts: dict[int, int], total: int) -> dict[int, float]:
    return {day: (count / total if total else 0.0) for day, count in counts.items()}


def comparability(ctx: CheckContext) -> CheckResult | None:
    if len(ctx.periods) < 2:
        return None
    sub_checks = ctx.profile.section("comparability", "sub_checks", default=[]) or []
    tolerance = float(ctx.profile.section("comparability", "weekday_mix_tolerance", default=0.10))

    left, right = ctx.periods[0], ctx.periods[1]
    findings: list[dict[str, Any]] = []

    if "window_days" in sub_checks:
        findings.append(
            {
                "sub_check": "window_days",
                "comparable": left.days == right.days,
                "left": left.days,
                "right": right.days,
                "delta_days": right.days - left.days,
                "note": "absolute metrics must be shown next to daily averages"
                if left.days != right.days
                else "",
            }
        )

    if "promo_days" in sub_checks:
        left_promo = len(ctx.calendar.promo_dates(left))
        right_promo = len(ctx.calendar.promo_dates(right))
        findings.append(
            {
                "sub_check": "promo_days",
                "comparable": left_promo == right_promo,
                "left": left_promo,
                "right": right_promo,
                "left_share": round(left_promo / left.days, 4),
                "right_share": round(right_promo / right.days, 4),
            }
        )

    if "holiday_days" in sub_checks:
        left_holidays = len(ctx.calendar.holiday_dates(left))
        right_holidays = len(ctx.calendar.holiday_dates(right))
        findings.append(
            {
                "sub_check": "holiday_days",
                "comparable": left_holidays == right_holidays,
                "left": left_holidays,
                "right": right_holidays,
            }
        )

    if "weekday_mix" in sub_checks:
        left_counts = weekday_counts(left.dates())
        right_counts = weekday_counts(right.dates())
        left_share = _weekday_share(left_counts, left.days)
        right_share = _weekday_share(right_counts, right.days)
        worst = max(range(7), key=lambda day: abs(left_share[day] - right_share[day]))
        worst_delta = abs(left_share[worst] - right_share[worst])
        findings.append(
            {
                "sub_check": "weekday_mix",
                "comparable": worst_delta <= tolerance,
                "left": {str(k): v for k, v in left_counts.items()},
                "right": {str(k): v for k, v in right_counts.items()},
                "max_share_delta": round(worst_delta, 4),
                "worst_weekday": worst,
                "tolerance": tolerance,
            }
        )

    if not any(not f["comparable"] for f in findings):
        return CheckResult(
            id="trap.comparability",
            level="info",
            action="none",
            message="the two windows are comparable on every configured sub-check",
            impact={"sub_checks": findings},
        )

    return CheckResult(
        id="trap.comparability",
        level="warn",
        action="note",
        message="the two windows differ in ways that move the numbers; see sub-checks",
        impact={"sub_checks": findings},
    )


RULES = [comparability]
