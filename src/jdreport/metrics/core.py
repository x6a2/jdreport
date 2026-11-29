"""Sales, series and period-level facts.

Two rules shape every number here.

**Order level vs line level.** GMV, AOV and order counts are computed from one
row per order (``order_amount`` taken once), because an order for three SKUs is
still one order and still one amount.  Anything that has to know *which SKU*
earned the money groups by line and uses ``line_gmv``, which was allocated to
sum back to the order amount.  Mixing the two is how a report ends up with GMV
that changes depending on which chart you look at.

**Ratios carry their denominator.**  Every rate in the output is a plain 0-1
number, and the field next to it says what it was divided by, so a reader can
recompute it.  A rate whose denominator is zero is ``null`` with a reason, not
``0``.
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pandas as pd

from ..periods import Calendar, Period, Segment, weekday_counts, weekday_labels


def ratio(numerator: float | int | None, denominator: float | int | None) -> float | None:
    if numerator is None or denominator in (None, 0):
        return None
    return float(numerator) / float(denominator)


def stable(value: float, digits: int) -> float:
    """Round half-up at ``digits``, after collapsing floating-point noise.

    ``round()`` rounds the *exact binary* value, so a number that only lands on
    a boundary because numpy summed forty thousand floats in a different order
    rounds one way on Windows and the other way on Linux -- CI found a daily AOV
    of 220.675 coming out as 220.68 and 220.67 on the same data.  Snapping to
    four extra digits first removes that noise (the error is around 1e-12), and
    half-up then gives the same cent everywhere.
    """
    snapped = Decimal(repr(round(float(value), digits + 4)))
    return float(snapped.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


def money(value: float | None) -> float | None:
    if value is None:
        return None
    if value != value:  # NaN
        return None
    return stable(value, 2)


def rate(value: float | None) -> float | None:
    if value is None or value != value:
        return None
    return stable(value, 6)


def _mean(values: Sequence[float]) -> float | None:
    if not len(values):
        return None
    return float(sum(values) / len(values))


@dataclass
class PeriodData:
    period: Period
    lines: pd.DataFrame
    orders: pd.DataFrame

    @property
    def orders_n(self) -> int:
        return int(len(self.orders))

    @property
    def gmv(self) -> float:
        return float(self.orders["order_amount"].sum()) if not self.orders.empty else 0.0

    @property
    def units(self) -> int:
        return int(self.lines["qty"].sum()) if not self.lines.empty else 0

    def is_valid(self) -> pd.Series:
        status = self.orders["status"].astype(str)
        return (status != "cancelled") & (self.orders["order_amount"].fillna(0) > 0)


def prepare_period(sales: pd.DataFrame, period: Period, *, drop_deleted_rows: bool = True) -> PeriodData:
    """Slice one period and collapse lines to orders.

    ``drop_deleted_rows`` exists for the UI, which lets a user keep the rows a
    ``(删除)`` status flagged so they can see what the repair was worth.  The
    CLI always takes the default: deleted rows never reach the metrics.
    """
    window = sales[(sales["date"] >= pd.Timestamp(period.start)) & (sales["date"] <= pd.Timestamp(period.end))]
    if drop_deleted_rows:
        window = window[~window["is_deleted"].astype(bool)]
    if window.empty:
        empty_orders = pd.DataFrame(
            columns=["order_id", "order_amount", "status", "buyer_hash", "date", "placed_at", "merchant_recv", "payable"]
        )
        return PeriodData(period=period, lines=window, orders=empty_orders)

    orders = (
        window.groupby("order_id", sort=False)
        .agg(
            order_amount=("order_amount", "first"),
            status=("status", "first"),
            buyer_hash=("buyer_hash", "first"),
            date=("date", "first"),
            placed_at=("placed_at", "first"),
            merchant_recv=("merchant_recv", "first"),
            payable=("payable", "first"),
        )
        .reset_index()
    )
    return PeriodData(period=period, lines=window.reset_index(drop=True), orders=orders)


def sales_metrics(data: PeriodData, calendar: Calendar) -> dict[str, Any]:
    orders = data.orders
    lines = data.lines
    gmv = data.gmv
    units = data.units
    orders_n = data.orders_n
    days = data.period.days

    valid = data.is_valid()
    valid_orders = int(valid.sum())
    valid_gmv = float(orders.loc[valid, "order_amount"].sum()) if valid_orders else 0.0

    buyers = int(orders["buyer_hash"].nunique()) if "buyer_hash" in orders else 0
    per_buyer = orders[orders["buyer_hash"].notna()].groupby("buyer_hash").size()
    repeat_buyers = int((per_buyer > 1).sum()) if len(per_buyer) else 0

    gross = float((lines["price_used"] * lines["qty"].astype("float64")).sum()) if not lines.empty else 0.0
    recv = float(orders["merchant_recv"].sum()) if not orders.empty else 0.0

    return {
        "gmv": money(gmv),
        "gmv_daily": money(gmv / days),
        "gmv_denominator_days": days,
        "orders": orders_n,
        "orders_daily": stable(orders_n / days, 4),
        "units": units,
        "aov": money(ratio(gmv, orders_n)),
        "aov_denominator": "orders",
        "asp": money(ratio(gmv, units)),
        "asp_denominator": "units",
        "recv": money(recv),
        "valid_orders": valid_orders,
        "valid_gmv": money(valid_gmv),
        "cancel_rate": rate(1 - ratio(valid_orders, orders_n)) if orders_n else None,
        "cancel_rate_denominator": "orders (including cancelled)",
        "valid_order_rate": rate(ratio(valid_orders, orders_n)),
        "discount_rate": rate(1 - ratio(gmv, gross)) if gross else None,
        "discount_rate_denominator": "sum of list price x qty",
        "buyers": buyers,
        "repeat_rate": rate(ratio(repeat_buyers, buyers)),
        "repeat_rate_denominator": "buyers with at least one order",
        "arpo": money(ratio(gmv, buyers)),
        "arpo_denominator": "buyers",
        "promo_days": len(calendar.promo_dates(data.period)),
    }


def daily_series(data: PeriodData, calendar: Calendar, locale: str = "zh-CN") -> list[dict[str, Any]]:
    period = data.period
    if data.orders.empty:
        return [
            {
                "date": day.isoformat(),
                "gmv": 0.0,
                "orders": 0,
                "aov": None,
                "units": 0,
                "promo": calendar.phase_of(day) is not None,
            }
            for day in period.dates()
        ]
    daily = data.orders.groupby("date").agg(gmv=("order_amount", "sum"), orders=("order_id", "count"))
    units = data.lines.groupby("date")["qty"].sum()
    out: list[dict[str, Any]] = []
    for day in period.dates():
        stamp = pd.Timestamp(day)
        row = daily.loc[stamp] if stamp in daily.index else None
        out.append(
            {
                "date": day.isoformat(),
                "gmv": money(float(row["gmv"])) if row is not None else 0.0,
                "orders": int(row["orders"]) if row is not None else 0,
                "aov": money(ratio(float(row["gmv"]), int(row["orders"]))) if row is not None else None,
                "units": int(units.get(stamp, 0)),
                "promo": calendar.phase_of(day) is not None,
            }
        )
    return out


def cv_of(daily: Sequence[dict[str, Any]]) -> float | None:
    values = [float(day["gmv"]) for day in daily]
    if len(values) < 2:
        return None
    series = pd.Series(values, dtype="float64")
    mean = float(series.mean())
    if mean == 0:
        return None
    return stable(float(series.std(ddof=1) / mean), 4)


def peak_day(daily: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    if not daily:
        return None
    best = max(daily, key=lambda day: (day["gmv"] or 0.0))
    return {"date": best["date"], "gmv": best["gmv"], "orders": best["orders"]}


def hourly_series(data: PeriodData) -> list[dict[str, Any]]:
    hours = list(range(24))
    if data.orders.empty:
        return [{"hour": hour, "gmv": 0.0, "orders": 0} for hour in hours]
    lines = data.lines.dropna(subset=["hour"])
    grouped = lines.groupby("hour").agg(gmv=("line_gmv", "sum"))
    orders = data.orders.copy()
    orders["hour"] = pd.to_datetime(orders["placed_at"]).dt.hour
    order_counts = orders.groupby("hour")["order_id"].count()
    return [
        {
            "hour": hour,
            "gmv": money(float(grouped["gmv"].get(hour, 0.0))),
            "orders": int(order_counts.get(hour, 0)),
        }
        for hour in hours
    ]


def weekday_series(data: PeriodData, locale: str = "zh-CN") -> list[dict[str, Any]]:
    labels = weekday_labels(locale)
    counts = weekday_counts(data.period.dates())
    if data.orders.empty:
        return [
            {"weekday": index, "label": labels[index], "gmv": 0.0, "orders": 0, "days": counts[index]}
            for index in range(7)
        ]
    orders = data.orders.copy()
    orders["weekday"] = pd.to_datetime(orders["date"]).dt.weekday
    grouped = orders.groupby("weekday").agg(gmv=("order_amount", "sum"), orders=("order_id", "count"))
    return [
        {
            "weekday": index,
            "label": labels[index],
            "gmv": money(float(grouped["gmv"].get(index, 0.0))),
            "orders": int(grouped["orders"].get(index, 0)),
            "days": counts[index],
        }
        for index in range(7)
    ]


def segment_series(data: PeriodData, calendar: Calendar) -> list[dict[str, Any]]:
    segments: list[Segment] = calendar.segments(data.period)
    out: list[dict[str, Any]] = []
    for segment in segments:
        start, end = min(segment.dates), max(segment.dates)
        mask = (data.orders["date"] >= pd.Timestamp(start)) & (data.orders["date"] <= pd.Timestamp(end))
        orders = data.orders[mask]
        line_mask = (data.lines["date"] >= pd.Timestamp(start)) & (data.lines["date"] <= pd.Timestamp(end))
        lines = data.lines[line_mask]
        gmv = float(orders["order_amount"].sum()) if not orders.empty else 0.0
        out.append(
            {
                "id": segment.id,
                "label": segment.label,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "days": segment.days,
                "gmv": money(gmv),
                "gmv_daily": money(gmv / segment.days) if segment.days else None,
                "orders": int(len(orders)),
                "units": int(lines["qty"].sum()) if not lines.empty else 0,
                "aov": money(ratio(gmv, len(orders))),
            }
        )
    return out


VALUE_BINS: tuple[float, ...] = (0, 50, 100, 150, 200, 250, 300, 400, 600, float("inf"))


def _bin_label(low: float, high: float) -> str:
    if high == float("inf"):
        return f"{low:.0f}+"
    if low == 0:
        return f"<{high:.0f}"
    return f"{low:.0f}-{high:.0f}"


def order_value_hist(
    orders: pd.DataFrame, edges: Sequence[float] = VALUE_BINS
) -> list[dict[str, Any]]:
    """Order-value distribution, in bins, for the AOV chart.

    Bins are fixed and locale-independent: a reader comparing two periods must
    see the same bucket boundaries, and a chart with locally named buckets
    cannot be diffed against last month's.
    """
    amounts = (
        pd.to_numeric(orders["order_amount"], errors="coerce").dropna()
        if not orders.empty
        else pd.Series(dtype="float64")
    )
    total_orders = int(len(amounts))
    total_gmv = float(amounts.sum()) if total_orders else 0.0
    rows: list[dict[str, Any]] = []
    for low, high in itertools.pairwise(edges):
        mask = amounts >= low if high == float("inf") else (amounts >= low) & (amounts < high)
        bucket = amounts[mask]
        rows.append(
            {
                "label": _bin_label(low, high),
                "low": None if low == 0 else float(low),
                "high": None if high == float("inf") else float(high),
                "orders": int(len(bucket)),
                "gmv": money(float(bucket.sum())),
                "share": rate(ratio(len(bucket), total_orders)),
                "gmv_share": rate(ratio(float(bucket.sum()), total_gmv)),
            }
        )
    return rows


def decompose_growth(previous: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    """Split a GMV change into volume, price and the term they share.

    ``gmv = orders x aov``, so the growth rate splits exactly:
    ``g1 = o1 + a1 + o1*a1`` in rate space.  The three parts add up to the GMV
    growth rate, which is the only version of this decomposition a reader can
    check with a calculator.  (A log decomposition would add up in logs, not in
    the percentages the sentence prints, and then the sentence's own numbers
    would not sum.)
    """
    gmv_pct = ratio(
        (current.get("gmv") or 0) - (previous.get("gmv") or 0), previous.get("gmv")
    )
    orders_pct = ratio(
        (current.get("orders") or 0) - (previous.get("orders") or 0), previous.get("orders")
    )
    aov_pct = ratio((current.get("aov") or 0) - (previous.get("aov") or 0), previous.get("aov"))
    if gmv_pct is None or orders_pct is None or aov_pct is None:
        return {
            "gmv_pct": None,
            "volume_pct": None,
            "price_pct": None,
            "interaction_pct": None,
            "method": "gmv = orders x aov",
        }
    interaction = orders_pct * aov_pct
    return {
        "gmv_pct": rate(gmv_pct),
        "volume_pct": rate(orders_pct),
        "price_pct": rate(aov_pct),
        "interaction_pct": rate(interaction),
        "method": "gmv = orders x aov",
    }


__all__ = [
    "VALUE_BINS",
    "PeriodData",
    "cv_of",
    "daily_series",
    "decompose_growth",
    "hourly_series",
    "money",
    "order_value_hist",
    "peak_day",
    "prepare_period",
    "rate",
    "ratio",
    "sales_metrics",
    "segment_series",
    "weekday_series",
]
