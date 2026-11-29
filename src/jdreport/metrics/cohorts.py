"""Cohorts: is this period's growth new customers or the same ones again?

A GMV increase reads very differently depending on the answer:

* if the second period's buyers are mostly new, the money came from acquisition;
* if they are mostly returning, it came from the existing base (and the
  "growth" may be a promotion pulling forward demand);
* an AOV gap between the two groups says whether the new buyers are small
  trials or big replacements.

Buyers are pseudonyms (``buyer_hash``), so this module never sees an account.
"""

from __future__ import annotations

from typing import Any

from .core import PeriodData, money, rate, ratio


def buyer_ids(data: PeriodData) -> set[str]:
    if data.orders.empty or "buyer_hash" not in data.orders:
        return set()
    values = data.orders["buyer_hash"].dropna().astype(str)
    return set(values)


def retention_metrics(previous: PeriodData, current: PeriodData) -> dict[str, Any]:
    first = buyer_ids(previous)
    second = buyer_ids(current)
    if not second:
        return {
            "cross_period_return_rate": None,
            "new_buyer_share": None,
            "old_buyer_gmv_share": None,
            "old_aov": None,
            "new_aov": None,
            "previous_buyers": len(first),
            "current_buyers": 0,
        }

    returned = first & second
    new_buyers = second - first

    orders = current.orders
    hashes = orders["buyer_hash"].astype("string")
    total_gmv = float(orders["order_amount"].sum()) or 0.0
    old_mask = hashes.isin(returned)
    new_mask = hashes.isin(new_buyers)
    old_gmv = float(orders.loc[old_mask, "order_amount"].sum())
    new_gmv = float(orders.loc[new_mask, "order_amount"].sum())

    old_orders = orders.loc[old_mask].groupby("buyer_hash").size()
    new_orders = orders.loc[new_mask].groupby("buyer_hash").size()

    return {
        "cross_period_return_rate": rate(ratio(len(returned), len(first)) or 0.0) if first else None,
        "cross_period_return_rate_denominator": "buyers in the previous period",
        "previous_buyers": len(first),
        "current_buyers": len(second),
        "returning_buyers": len(returned),
        "new_buyers": len(new_buyers),
        "new_buyer_share": rate(ratio(len(new_buyers), len(second)) or 0.0),
        "new_buyer_share_denominator": "buyers in this period",
        "old_buyer_gmv": money(old_gmv),
        "new_buyer_gmv": money(new_gmv),
        "old_buyer_gmv_share": rate(old_gmv / total_gmv) if total_gmv else None,
        "old_buyer_gmv_share_denominator": "GMV in this period",
        "old_aov": money(ratio(old_gmv, len(old_orders))),
        "new_aov": money(ratio(new_gmv, len(new_orders))),
        "aov_gap": money((ratio(old_gmv, len(old_orders)) or 0.0) - (ratio(new_gmv, len(new_orders)) or 0.0))
        if len(old_orders) and len(new_orders)
        else None,
    }


__all__ = ["buyer_ids", "retention_metrics"]
