"""Periods, the promo calendar, segments and price bands.

Everything here is derived from the profile, never hard-coded: the calendar is
data (a shop has a different shopping festival every year), and periods come
from the command line because only the analyst knows which two exports they
mean to compare.

Two derived facts matter downstream:

* **promo days** -- any day of a period that falls inside a promo phase.  This
  is the number the comparability check compares, and the number that explains
  a GMV spike before any judgement is written.
* **segments** -- the promo phases clipped to the period, plus the leftover
  "baseline" days.  Segments partition the period exactly, which is what makes
  ``Σ segment.gmv == gmv`` a real invariant rather than a hope.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from .mapping.profile import Profile

WEEKDAY_NAMES_ZH = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
WEEKDAY_NAMES_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def parse_date(value: Any) -> date:
    if isinstance(value, date) and not hasattr(value, "hour"):
        return value
    if hasattr(value, "date") and not isinstance(value, date):
        return value.date()
    return date.fromisoformat(str(value)[:10])


@dataclass(frozen=True, order=True)
class Period:
    id: str
    label: str
    start: date
    end: date

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError(f"period {self.id}: end {self.end} precedes start {self.start}")

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def contains(self, day: date) -> bool:
        return self.start <= day <= self.end

    def dates(self) -> list[date]:
        return [self.start + timedelta(days=i) for i in range(self.days)]

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "days": self.days,
        }


def parse_period_arg(text: str) -> Period:
    """``P1=2026-09-24:2026-10-23`` -> Period."""
    if "=" not in text or ":" not in text:
        raise ValueError(f"bad --period {text!r}; expected ID=YYYY-MM-DD:YYYY-MM-DD")
    ident, window = text.split("=", 1)
    start_text, end_text = window.split(":", 1)
    start, end = date.fromisoformat(start_text.strip()), date.fromisoformat(end_text.strip())
    return Period(id=ident.strip(), label=ident.strip(), start=start, end=end)


def parse_periods(values: Sequence[str]) -> list[Period]:
    periods = [parse_period_arg(v) for v in values]
    ids = [p.id for p in periods]
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate period ids in {ids}")
    return periods


@dataclass(frozen=True)
class Phase:
    id: str
    label: str
    start: date
    end: date

    def contains(self, day: date) -> bool:
        return self.start <= day <= self.end


@dataclass(frozen=True)
class Segment:
    id: str
    label: str
    dates: tuple[date, ...]

    @property
    def days(self) -> int:
        return len(self.dates)

    def contains(self, day: date) -> bool:
        return day in set(self.dates)


def _label(raw: Any, fallback: str) -> str:
    if isinstance(raw, Mapping):
        return str(raw.get("zh-CN") or raw.get("en-US") or fallback)
    return str(raw or fallback)


class Calendar:
    """Promo phases, holidays and segments, read once from the profile."""

    def __init__(self, profile: Profile) -> None:
        self.profile = profile
        self.phases: list[Phase] = []
        self.events: list[dict[str, Any]] = []
        for event in profile.section("promo_calendar", "events", default=[]) or []:
            self.events.append(dict(event))
            for phase in event.get("phases") or []:
                self.phases.append(
                    Phase(
                        id=str(phase["id"]),
                        label=_label(phase.get("label"), str(phase["id"])),
                        start=parse_date(phase["start"]),
                        end=parse_date(phase["end"]),
                    )
                )
        self.holidays: list[tuple[str, str, date, date]] = []
        for item in profile.section("holidays", default=[]) or []:
            self.holidays.append(
                (
                    str(item.get("id", "")),
                    _label(item.get("label"), "holiday"),
                    parse_date(item["start"]),
                    parse_date(item["end"]),
                )
            )

    # -- promo -------------------------------------------------------------
    def phase_of(self, day: date) -> Phase | None:
        for phase in self.phases:
            if phase.contains(day):
                return phase
        return None

    def promo_dates(self, period: Period) -> list[date]:
        return [day for day in period.dates() if self.phase_of(day) is not None]

    def holiday_dates(self, period: Period) -> list[date]:
        out: list[date] = []
        for _, _, start, end in self.holidays:
            cursor = max(start, period.start)
            stop = min(end, period.end)
            while cursor <= stop:
                out.append(cursor)
                cursor += timedelta(days=1)
        return sorted(set(out))

    # -- segments ----------------------------------------------------------
    def segments(self, period: Period) -> list[Segment]:
        strategy = str(self.profile.section("segments", "strategy", default="promo_phases_plus_baseline"))
        if strategy != "promo_phases_plus_baseline":
            baseline = self._baseline_segment(period)
            return [baseline]
        out: list[Segment] = []
        covered: set[date] = set()
        for phase in self.phases:
            start, end = max(phase.start, period.start), min(phase.end, period.end)
            if start > end:
                continue
            days = tuple(start + timedelta(days=i) for i in range((end - start).days + 1))
            out.append(Segment(id=phase.id, label=phase.label, dates=days))
            covered.update(days)
        rest = tuple(day for day in period.dates() if day not in covered)
        if rest:
            out.append(self._baseline_segment(period, dates=rest))
        return out

    def _baseline_segment(self, period: Period, dates: Iterable[date] | None = None) -> Segment:
        baseline = self.profile.section("segments", "baseline", default={}) or {}
        return Segment(
            id=str(baseline.get("id", "baseline")),
            label=_label(baseline.get("label"), "baseline"),
            dates=tuple(dates if dates is not None else period.dates()),
        )


@dataclass(frozen=True)
class Band:
    id: str
    label: str
    min: float | None
    max: float | None

    def contains(self, value: float) -> bool:
        if self.min is not None and value < self.min:
            return False
        return not (self.max is not None and value >= self.max)


class PriceBands:
    def __init__(self, profile: Profile) -> None:
        self.basis = str(profile.section("price_bands", "basis", default="list_price"))
        self.bands: list[Band] = []
        for raw in profile.section("price_bands", "bins", default=[]) or []:
            self.bands.append(
                Band(
                    id=str(raw["id"]),
                    label=_label(raw.get("label"), str(raw["id"])),
                    min=float(raw["min"]) if raw.get("min") is not None else None,
                    max=float(raw["max"]) if raw.get("max") is not None else None,
                )
            )
        self.unknown = Band(id="unknown", label="未分箱", min=None, max=None)

    def assign(self, value: float | None) -> Band:
        if value is None or value != value:
            return self.unknown
        for band in self.bands:
            if band.contains(float(value)):
                return band
        return self.unknown

    def ids(self) -> list[str]:
        return [band.id for band in self.bands] + [self.unknown.id]


def weekday_counts(dates: Iterable[date]) -> dict[int, int]:
    counts = {index: 0 for index in range(7)}
    for day in dates:
        counts[day.weekday()] += 1
    return counts


def weekday_labels(locale: str = "zh-CN") -> list[str]:
    return WEEKDAY_NAMES_EN if locale.startswith("en") else WEEKDAY_NAMES_ZH


__all__ = [
    "WEEKDAY_NAMES_EN",
    "WEEKDAY_NAMES_ZH",
    "Band",
    "Calendar",
    "Period",
    "Phase",
    "PriceBands",
    "Segment",
    "parse_date",
    "parse_period_arg",
    "parse_periods",
    "weekday_counts",
    "weekday_labels",
]
