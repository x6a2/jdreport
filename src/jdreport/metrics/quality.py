"""How complete is each mapped field, and what does it actually contain.

This is the panel the profiling tools get right: a reader who is about to
trust a number should first see whether the column behind it is mostly empty,
almost always the same value, or full of 2,000 distinct strings.  It is
computed from the *cleaned* frames, so it describes what the metrics really
saw, not what the file claimed.

Rules that keep it honest and small:

* a field is listed only when the profile maps it (no invented fields);
* ``top`` values are emitted only for low-cardinality fields, and never for
  identifiers -- a "top order id" is noise, and a hashed buyer is not a value
  anyone should read;
* an empty column is reported as ``filled: 0``, never as "fine".
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pandas import DataFrame

__all__ = ["ID_FIELDS", "column_profile", "worst_columns"]

#: Fields whose values are identifiers: a frequency table of them says nothing.
ID_FIELDS = frozenset(
    {
        "order_id",
        "service_id",
        "sku_id",
        "buyer_account",
        "buyer_hash",
        "file",
        "source_file",
    }
)

LOW_CARDINALITY = 25
TOP_LIMIT = 5


def _filled(series: Any) -> int:
    """Count values a reader would call present: not null, not blank text.

    Text is tested by trying the string view, not by checking `dtype == object`:
    pandas 3 gives text columns the `str` dtype, and a dtype check would count
    every blank string as a value.
    """
    try:
        text = series.astype("string")
    except (TypeError, ValueError):  # pragma: no cover - exotic dtypes
        return int(series.notna().sum())
    return int((text.notna() & (text.str.strip() != "")).sum())


def _top_values(series: Any, limit: int) -> list[dict[str, Any]]:
    counts = series.dropna()
    if series.dtype == object:
        counts = counts.astype("string")
        counts = counts[counts.str.strip() != ""]
    if counts.empty:
        return []
    ordered = counts.value_counts().head(limit)
    return [{"value": str(value), "count": int(count)} for value, count in ordered.items()]


def column_profile(
    frame: DataFrame,
    fields: Sequence[str],
    *,
    top_limit: int = TOP_LIMIT,
    low_cardinality: int = LOW_CARDINALITY,
) -> list[dict[str, Any]]:
    """One row per mapped field, in the profile's own field order."""
    total = int(len(frame))
    out: list[dict[str, Any]] = []
    for field in fields:
        if field not in frame.columns:
            continue
        series = frame[field]
        filled = _filled(series)
        distinct = int(series.nunique(dropna=True))
        row: dict[str, Any] = {
            "field": field,
            "filled": filled,
            "total": total,
            "share": round(filled / total, 6) if total else None,
            "distinct": distinct,
            "top": [],
            "notes": [],
        }
        if field not in ID_FIELDS and 1 < distinct <= low_cardinality:
            row["top"] = _top_values(series, top_limit)
        if total and filled < total:
            row["notes"].append(f"blank_rows:{total - filled}")
        if total and distinct == 1:
            row["notes"].append("single_value")
        if (
            series.dtype == object
            and field not in ID_FIELDS
            and distinct > max(low_cardinality, total // 2)
        ):
            row["notes"].append("high_cardinality")
        out.append(row)
    return out


def worst_columns(
    rows: Iterable[Mapping[str, Any]], limit: int = 8, *, concerns_only: bool = True
) -> list[Mapping[str, Any]]:
    """The fields a reader should look at first: emptiest, then single-valued.

    With ``concerns_only`` a fully filled, genuinely varied column is left out:
    a list of fields that are all fine teaches a reader to skip the list.
    """
    ranked = sorted(
        rows,
        key=lambda row: (
            row.get("share") if row.get("share") is not None else 1.0,
            0 if int(row.get("distinct") or 0) <= 1 else 1,
            -int(row.get("distinct") or 0),
        ),
    )
    if concerns_only:
        ranked = [
            row
            for row in ranked
            if (row.get("share") is not None and float(row["share"]) < 0.999)
            or int(row.get("distinct") or 0) <= 1
        ]
    return ranked[:limit]


#: Fields whose composition a shop owner actually reads as "mix".
MIX_FIELDS = ("status", "source", "invoice_type", "price_band", "brand", "expectation")

#: A shift smaller than this is noise at fixture scale, and noise in a table.
DRIFT_MIN_SHARE = 0.02


def mixture(
    rows: Sequence[Mapping[str, Any]], *, fields: Sequence[str] = MIX_FIELDS
) -> dict[str, dict[str, float]]:
    """value -> share, for the low-cardinality fields worth comparing."""
    out: dict[str, dict[str, float]] = {}
    for row in rows:
        field = str(row.get("field"))
        if field not in fields:
            continue
        total = row.get("filled") or 0
        if not total:
            continue
        shares = {
            str(item["value"]): float(item["count"]) / float(total) for item in row.get("top") or []
        }
        if shares:
            out[field] = shares
    return out


def drift(
    previous: Sequence[Mapping[str, Any]],
    current: Sequence[Mapping[str, Any]],
    *,
    minimum: float = DRIFT_MIN_SHARE,
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Where the mix moved between two periods, biggest move first.

    Only the union of the two frequency tables is compared, and only moves of
    at least ``minimum`` share are reported: a table of 0.1-point wobbles is
    noise dressed as insight.
    """
    left = mixture(previous)
    right = mixture(current)
    rows: list[dict[str, Any]] = []
    for field in sorted(set(left) | set(right)):
        values = set(left.get(field, {})) | set(right.get(field, {}))
        for value in values:
            before = left.get(field, {}).get(value, 0.0)
            after = right.get(field, {}).get(value, 0.0)
            delta = after - before
            if abs(delta) < minimum:
                continue
            rows.append(
                {
                    "field": field,
                    "value": value,
                    "previous_share": round(before, 6),
                    "current_share": round(after, 6),
                    "delta_pp": round(delta * 100, 2),
                }
            )
    rows.sort(key=lambda row: (-abs(row["delta_pp"]), row["field"], row["value"]))
    # "+2.3pp completed" and "-2.3pp cancelled" are the same fact told twice.
    # Keep the gain; a field that only lost keeps its single biggest loss.
    gained = {row["field"] for row in rows if row["delta_pp"] > 0}
    kept: list[dict[str, Any]] = []
    seen_loss: set[str] = set()
    for row in rows:
        if row["field"] in gained and row["delta_pp"] < 0:
            continue
        if row["delta_pp"] < 0:
            if row["field"] in seen_loss:
                continue
            seen_loss.add(row["field"])
        kept.append(row)
    return kept[:limit]
