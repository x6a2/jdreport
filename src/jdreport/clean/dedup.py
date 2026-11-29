"""Two exports, one overlapping day.

The shop re-exports its orders; the new file starts where the old one ended, so
one calendar day appears in both.  Concatenating the two files double-counts
that day -- and because window filtering is by date, *both* copies land in the
newer period, which inflates exactly the period people care about most.

The rule: when a day appears in several files, the file with the later window
wins and the earlier copy of that day is dropped -- but only if the rows really
are the same rows.  If they are not (one export is partial, a status was
updated, a price changed), dropping would silently lose data, so the day is
kept in both and flagged for review instead.

"Same rows" means the same multiset of row signatures, not just the same row
count: an export that dropped one order and gained another would pass a count
check and fail this one.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from ..mapping.extract import SOURCE_FILE

DEFAULT_SIGNATURE = (
    "order_id",
    "sku_id",
    "qty",
    "order_amount",
    "status_raw",
    "placed_at",
)
RATIO_LOW, RATIO_HIGH = 0.8, 1.2


@dataclass
class Overlap:
    day: date
    kept_file: str
    dropped: dict[str, int] = field(default_factory=dict)
    rows: int = 0
    ratio: float = 1.0
    identical: bool = True
    action: str = "drop"

    def as_dict(self) -> dict[str, Any]:
        return {
            "day": self.day.isoformat(),
            "kept_file": self.kept_file,
            "dropped": dict(self.dropped),
            "rows": self.rows,
            "ratio": round(self.ratio, 3),
            "identical": self.identical,
            "action": self.action,
        }


@dataclass
class DedupResult:
    frame: pd.DataFrame
    overlaps: list[Overlap] = field(default_factory=list)
    dropped_rows: int = 0

    @property
    def dropped_overlaps(self) -> list[Overlap]:
        return [o for o in self.overlaps if o.action == "drop"]

    @property
    def flagged_overlaps(self) -> list[Overlap]:
        return [o for o in self.overlaps if o.action != "drop"]


def _signature(df: pd.DataFrame, columns: Sequence[str]) -> pd.Series:
    usable = [c for c in columns if c in df.columns]
    if not usable:
        usable = [c for c in df.columns if not c.startswith("__")]
    if not usable:
        return pd.Series([""] * len(df), index=df.index)
    return df[usable].astype("string").fillna("<na>").agg("|".join, axis=1)


def file_windows(df: pd.DataFrame, date_col: str = "date", file_col: str = SOURCE_FILE) -> dict[str, date]:
    """First date seen per file: the export's own window start."""
    windows: dict[str, date] = {}
    for name, group in df.groupby(file_col, sort=False):
        days = group[date_col].dropna()
        if len(days):
            windows[str(name)] = days.min().date()
    return windows


def resolve_duplicate_days(
    df: pd.DataFrame,
    *,
    date_col: str = "date",
    file_col: str = SOURCE_FILE,
    signature: Iterable[str] = DEFAULT_SIGNATURE,
) -> DedupResult:
    if df.empty or date_col not in df.columns or file_col not in df.columns:
        return DedupResult(frame=df)

    windows = file_windows(df, date_col, file_col)
    signatures = _signature(df, list(signature))

    drop_mask = pd.Series(False, index=df.index)
    overlaps: list[Overlap] = []
    dropped_rows = 0

    for day, day_frame in df.groupby(df[date_col].dt.date, sort=True):
        files = list(dict.fromkeys(day_frame[file_col].astype(str)))
        if len(files) < 2:
            continue
        names = day_frame[file_col].astype(str)
        counts = {name: int((names == name).sum()) for name in files}
        # The later window start is the newer export; it gets to keep the day.
        ordered = sorted(files, key=lambda name: windows.get(name, date.min), reverse=True)
        winner = ordered[0]
        day_sigs = signatures.loc[day_frame.index]
        winner_sigs = Counter(day_sigs[names == winner])

        overlap = Overlap(day=day, kept_file=winner, rows=counts[winner], action="drop")
        for loser in ordered[1:]:
            loser_rows = (names == loser).reindex(df.index, fill_value=False)
            loser_sigs = Counter(day_sigs[names == loser])
            biggest = max(counts[loser], counts[winner]) or 1
            ratio = min(counts[loser], counts[winner]) / biggest
            identical = loser_sigs == winner_sigs
            overlap.ratio = min(overlap.ratio, ratio) if overlap.dropped else ratio
            overlap.identical = overlap.identical and identical
            if identical and RATIO_LOW <= ratio <= RATIO_HIGH:
                overlap.dropped[loser] = counts[loser]
                drop_mask |= loser_rows
                dropped_rows += counts[loser]
            else:
                overlap.action = "review"
        overlaps.append(overlap)

    if dropped_rows:
        df = df[~drop_mask].copy()
    return DedupResult(frame=df, overlaps=overlaps, dropped_rows=dropped_rows)


__all__ = [
    "DEFAULT_SIGNATURE",
    "DedupResult",
    "Overlap",
    "file_windows",
    "resolve_duplicate_days",
]
