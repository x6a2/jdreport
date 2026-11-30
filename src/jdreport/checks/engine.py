"""The check engine: every trap becomes a named, inspectable finding.

A check is not an error.  It is a statement that something in the data is not
what a naive reader would assume, with three pieces of information attached:

* **level** -- how bad it is if ignored (``info`` / ``warn`` / ``block``).
* **action** -- what the pipeline already did about it (``note`` / ``drop`` /
  ``review`` / ``reject``).  The pipeline never silently repairs anything: if a
  check says ``drop``, the rows really were dropped, and the impact says how
  many and how much money they carried.
* **impact** -- numbers, not adjectives.

Checks run in a fixed order and are addressable by id, because the QA report
lists them and the mutation tests switch exactly one off
(``jdreport analyze --disable trap.header_offset``) to prove the output moves.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import pandas as pd

from ..clean.dedup import DedupResult
from ..clean.normalize import CleanStats
from ..ingest.reader import RawTable
from ..mapping.profile import Profile
from ..periods import Calendar, Period

Level = Literal["info", "warn", "block"]
Action = Literal["none", "note", "drop", "review", "reject"]

LEVEL_ORDER: dict[str, int] = {"info": 0, "warn": 1, "block": 2}


@dataclass
class CheckResult:
    id: str
    level: Level
    action: Action
    message: str
    impact: dict[str, Any] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)
    confirmed_by_user: bool | None = None
    confirmed_at: str | None = None

    @property
    def blocks(self) -> bool:
        return self.level == "block" and self.action == "reject"

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "level": self.level,
            "action": self.action,
            "message": self.message,
            "impact": self.impact,
        }
        if self.details:
            out["details"] = self.details
        out["confirmed_by_user"] = self.confirmed_by_user
        out["confirmed_at"] = self.confirmed_at
        return out


@dataclass
class CheckContext:
    profile: Profile
    calendar: Calendar
    periods: Sequence[Period]
    tables: dict[str, list[RawTable]]
    frames: dict[str, pd.DataFrame]
    dedup: DedupResult
    stats: dict[str, CleanStats] = field(default_factory=dict)
    disabled: frozenset[str] = frozenset()

    def frame(self, slot: str) -> pd.DataFrame:
        return self.frames.get(slot, pd.DataFrame())

    def tables_for(self, slot: str) -> list[RawTable]:
        return self.tables.get(slot, [])


class Rule(Protocol):
    id: str
    level: Level
    action: Action

    def run(self, ctx: CheckContext) -> CheckResult | None: ...


@dataclass
class FunctionRule:
    """A rule is just a named function; this keeps registration trivial."""

    id: str
    level: Level
    action: Action
    func: Callable[[CheckContext], CheckResult | None]

    def run(self, ctx: CheckContext) -> CheckResult | None:
        return self.func(ctx)


def run_checks(
    rules: Iterable[Rule], ctx: CheckContext, disable: Iterable[str] = ()
) -> list[CheckResult]:
    disabled = set(disable) | set(ctx.disabled)
    results: list[CheckResult] = []
    for rule in rules:
        if rule.id in disabled:
            continue
        result = rule.run(ctx)
        if result is None:
            continue
        if isinstance(result, (list, tuple)):
            # A rule may own several findings of its own (the profile's
            # assertions): each carries its own id, and disabling one must not
            # disable the others.
            for item in result:
                if item.id in disabled:
                    continue
                results.append(item)
            continue
        if result.id != rule.id:
            raise ValueError(f"rule {rule.id} returned a result with id {result.id}")
        results.append(result)
    return results


def summarize(results: Sequence[CheckResult]) -> dict[str, int]:
    counts = {"info": 0, "warn": 0, "block": 0}
    for result in results:
        counts[result.level] = counts.get(result.level, 0) + 1
    return counts


def blocking(results: Sequence[CheckResult]) -> list[CheckResult]:
    return [r for r in results if r.blocks]


__all__ = [
    "LEVEL_ORDER",
    "Action",
    "CheckContext",
    "CheckResult",
    "FunctionRule",
    "Level",
    "Rule",
    "blocking",
    "run_checks",
    "summarize",
]
