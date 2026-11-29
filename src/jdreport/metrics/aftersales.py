"""After-sales metrics: the cost side of what was sold.

Every rate here has a stated denominator, and the denominators are not
interchangeable: ``as_rate`` is per *order*, ``physical_return_rate`` is per
*unit*, ``refund_rate`` is per *yuan of receivables*.  Mixing them produces the
kind of number that survives a meeting and dies in an audit.

The right-censoring flag travels with the numbers rather than sitting in a
footnote, because a reader who only sees ``return_rate: 3.1%`` has no way to
know the export stopped ten days early.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pandas as pd

from ..mapping.profile import Profile
from .core import PeriodData, money, rate, ratio, stable


def link_services(data: PeriodData, after: pd.DataFrame) -> pd.DataFrame:
    """After-sales rows whose order belongs to this period, with lag in days."""
    if after.empty or data.orders.empty:
        return after.iloc[0:0].copy()
    order_ids = set(data.orders["order_id"].astype(str))
    linked = after[after["order_id"].astype(str).isin(order_ids)].copy()
    if linked.empty:
        return linked
    if linked["service_id"].notna().any():
        linked = linked.drop_duplicates("service_id", keep="first")
    placed = data.orders.set_index("order_id")["placed_at"]
    linked["order_placed_at"] = linked["order_id"].map(placed)
    delta = (linked["applied_at"] - linked["order_placed_at"]).dt.total_seconds() / 86400.0
    linked["lag_days"] = delta
    return linked


def _lag_bins(edges: Sequence[int]) -> list[tuple[float, float, str]]:
    stops = [float(edge) for edge in edges] + [float("inf")]
    labels: list[str] = []
    previous = 0.0
    for stop in stops:
        if stop == float("inf"):
            labels.append(f">{int(previous)}")
        elif previous == 0.0:
            labels.append(f"<{int(stop)}")
        else:
            labels.append(f"{int(previous)}-{int(stop)}")
        previous = stop
    bins: list[tuple[float, float, str]] = []
    previous = 0.0
    for stop, label in zip(stops, labels, strict=True):
        bins.append((previous, stop, label))
        previous = stop
    return bins


def lag_distribution(lags: pd.Series, edges: Sequence[int]) -> list[dict[str, Any]]:
    bins = _lag_bins(edges)
    total = int(lags.notna().sum())
    out: list[dict[str, Any]] = []
    for low, high, label in bins:
        if high == float("inf"):
            count = int(((lags >= low) & lags.notna()).sum())
        else:
            count = int(((lags >= low) & (lags < high)).sum())
        out.append(
            {
                "bin": label,
                "low_days": low,
                "high_days": None if high == float("inf") else high,
                "services": count,
                "share": rate(count / total) if total else None,
            }
        )
    return out


def reason_share(after: pd.DataFrame, column: str = "reason_l1") -> list[dict[str, Any]]:
    """Full counts, not a top-N dict: a missing reason must stay visible."""
    if after.empty or column not in after.columns:
        return []
    counts = after[column].fillna("(未填写)").value_counts(dropna=False)
    total = int(counts.sum())
    return [
        {"reason": str(reason), "services": int(count), "share": rate(int(count) / total)}
        for reason, count in counts.items()
    ]


def aftersales_metrics(
    data: PeriodData,
    after: pd.DataFrame,
    profile: Profile,
    *,
    estimated: bool,
) -> dict[str, Any]:
    vocab = profile.section("aftersales_vocab", default={}) or {}
    edges = [int(x) for x in (vocab.get("lag_bins_days") or [1, 2, 3, 5, 7, 15, 30])]
    threshold = float(vocab.get("lag_3d_threshold", 3))

    orders_n = data.orders_n
    units = data.units
    recv = float(data.orders["merchant_recv"].sum()) if not data.orders.empty else 0.0
    linked = link_services(data, after)

    as_orders = int(linked["order_id"].nunique()) if not linked.empty else 0
    as_services = int(len(linked))
    # How much of the export actually belongs to the orders being analysed: services
    # raised on orders that were deleted (or outside the window) never join, and a
    # reader who only sees as_services will wonder where the rest went.
    exported = int(len(after)) if not after.empty else 0
    unlinked = max(exported - as_services, 0)
    refund_amt = float(linked["refund_amount"].sum()) if not linked.empty else 0.0
    physical = linked[linked["is_physical"].astype(bool)] if not linked.empty else linked
    physical_units = int(physical["qty"].sum()) if not physical.empty else 0
    lags = linked["lag_days"] if not linked.empty else pd.Series(dtype="float64")

    by_variant: list[dict[str, Any]] = []
    if not linked.empty and "sku_id" in linked and "sku_id" in data.lines:
        variant_of_sku = data.lines.groupby("sku_id")["variant"].first()
        linked_variant = linked["sku_id"].map(variant_of_sku)
        linked = linked.assign(variant=linked_variant)
        orders_by_variant = data.lines.groupby("variant")["order_id"].nunique()
        services_by_variant = linked.groupby("variant")["order_id"].nunique()
        for variant, orders_count in orders_by_variant.items():
            services_count = int(services_by_variant.get(variant, 0))
            by_variant.append(
                {
                    "variant": str(variant),
                    "orders": int(orders_count),
                    "as_orders": services_count,
                    "as_rate": rate(services_count / int(orders_count)) if orders_count else None,
                }
            )
        by_variant.sort(key=lambda row: row["as_rate"] or 0, reverse=True)

    return {
        "estimated": bool(estimated),
        "estimated_reason": "after-sales export stops before the sales window ends"
        if estimated
        else None,
        "as_orders": as_orders,
        "as_services": as_services,
        "as_services_exported": exported,
        "as_services_unlinked": unlinked,
        "as_services_unlinked_note": "orders deleted from the export, or outside the window",

        "as_rate": rate(ratio(as_orders, orders_n) or 0.0) if orders_n else None,
        "as_rate_denominator": "orders in the period",
        "physical_return_units": physical_units,
        "physical_return_rate": rate(ratio(physical_units, units) or 0.0) if units else None,
        "physical_return_rate_denominator": "units sold in the period",
        "refund_amt": money(refund_amt),
        "refund_rate": rate(ratio(refund_amt, recv) or 0.0) if recv else None,
        "refund_rate_denominator": "merchant receivables in the period",
        "refund_per_order": money(ratio(refund_amt, as_orders)),
        "refund_per_order_denominator": "orders with at least one after-sales service",
        "as_cancel_rate": rate(float(linked["is_as_cancelled"].mean()) or 0.0)
        if not linked.empty
        else None,
        "as_cancel_rate_denominator": "after-sales services linked to the period",
        "auto_audit_rate": rate(float(linked["is_auto_audit"].mean()) or 0.0)
        if not linked.empty
        else None,
        "auto_audit_rate_denominator": "after-sales services linked to the period",
        "flash_refund_share": rate(float(linked["is_flash"].mean()) or 0.0)
        if not linked.empty
        else None,
        "flash_refund_share_denominator": "after-sales services linked to the period",
        "lag_days": lag_distribution(lags, edges),
        "lag_median_days": stable(float(lags.median()), 2) if lags.notna().any() else None,
        "lag_3d_share": rate(float((lags < threshold).sum()) / int(lags.notna().sum()))
        if lags.notna().any()
        else None,
        "lag_3d_share_denominator": f"services with a measurable lag, under {threshold:g} days",
        "lag_3d_threshold_days": threshold,
        "reason_share": reason_share(linked),
        "variant_aft_rate": by_variant,
    }


__all__ = ["aftersales_metrics", "lag_distribution", "link_services", "reason_share"]
