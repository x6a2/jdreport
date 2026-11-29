"""The seven invariants.

These are not tests of the code; they are tests of the *output*, and they run
on every analysis.  A facts file that fails one of them is not published -- if
the daily series does not add up to the period GMV, one of the two numbers is
wrong and the report would be quietly inconsistent.

1. sum(daily.gmv) == gmv
2. sum(segment.gmv) == gmv   (when the segments cover the whole window)
3. sum(price_band.gmv) == gmv
4. sum(variant.gmv) == gmv
5. sum(line_gmv) within an order == order_amount (tolerance 0.01)
6. valid_orders <= orders
7. no NaN / Infinity anywhere in facts (missing values must be null + reason)
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import pandas as pd

from .core import stable

TOLERANCE = 0.01


@dataclass
class Invariant:
    id: str
    ok: bool
    detail: str
    impact: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "ok": self.ok, "detail": self.detail}
        if self.impact is not None:
            out["impact"] = self.impact
        return out


def _close(a: float | None, b: float | None, tolerance: float = TOLERANCE) -> bool:
    if a is None or b is None:
        return a is b
    return abs(float(a) - float(b)) <= tolerance


def _sum_field(rows: Iterable[Mapping[str, Any]], field: str = "gmv") -> float:
    return float(sum((row.get(field) or 0.0) for row in rows))


def _period_rows(facts: Mapping[str, Any], period_id: str) -> Mapping[str, Any]:
    return {
        "sales": (facts.get("metrics", {}).get(period_id) or {}).get("sales") or {},
        "series": (facts.get("series", {}).get(period_id) or {}),
        "segments": facts.get("segments", {}).get(period_id) or [],
        "dimensions": facts.get("dimensions", {}).get(period_id) or {},
        "period": next((p for p in facts.get("periods", []) if p.get("id") == period_id), {}),
    }


def verify(
    facts: Mapping[str, Any],
    *,
    sales_lines: pd.DataFrame | None = None,
    tolerance: float = TOLERANCE,
) -> list[Invariant]:
    out: list[Invariant] = []
    period_ids = [str(p["id"]) for p in facts.get("periods", [])]

    for period_id in period_ids:
        rows = _period_rows(facts, period_id)
        gmv = rows["sales"].get("gmv")
        daily = (rows["series"] or {}).get("daily") or []

        daily_sum = stable(_sum_field(daily), 2)
        out.append(
            Invariant(
                id=f"inv.1.daily_gmv.{period_id}",
                ok=_close(daily_sum, gmv, tolerance),
                detail=f"sum(daily.gmv)={daily_sum} vs gmv={gmv}",
                impact={"daily_sum": daily_sum, "gmv": gmv, "days": len(daily)},
            )
        )

        segments = rows["segments"] or []
        covered_days = sum(int(s.get("days") or 0) for s in segments)
        window_days = int(rows["period"].get("days") or 0)
        if segments and covered_days == window_days:
            segment_sum = stable(_sum_field(segments), 2)
            out.append(
                Invariant(
                    id=f"inv.2.segment_gmv.{period_id}",
                    ok=_close(segment_sum, gmv, tolerance),
                    detail=f"sum(segment.gmv)={segment_sum} vs gmv={gmv}",
                    impact={"segment_sum": segment_sum, "gmv": gmv, "segment_days": covered_days},
                )
            )
        elif segments:
            out.append(
                Invariant(
                    id=f"inv.2.segment_gmv.{period_id}",
                    ok=False,
                    detail=(
                        f"segments cover {covered_days} of {window_days} days; "
                        "the invariant only holds on a full partition"
                    ),
                )
            )

        for field in ("price_band", "variant"):
            table = rows["dimensions"].get(field) or []
            if not table:
                continue
            total = stable(_sum_field(table), 2)
            identifier = 3 if field == "price_band" else 4
            out.append(
                Invariant(
                    id=f"inv.{identifier}.{field}_gmv.{period_id}",
                    ok=_close(total, gmv, tolerance),
                    detail=f"sum({field}.gmv)={total} vs gmv={gmv}",
                    impact={"sum": total, "gmv": gmv, "buckets": len(table)},
                )
            )

        sales = rows["sales"]
        orders = sales.get("orders")
        valid = sales.get("valid_orders")
        out.append(
            Invariant(
                id=f"inv.6.valid_orders.{period_id}",
                ok=(valid is None or orders is None or int(valid) <= int(orders)),
                detail=f"valid_orders={valid} <= orders={orders}",
            )
        )

    if sales_lines is not None and not sales_lines.empty and "line_gmv" in sales_lines.columns:
        sums = sales_lines.groupby("order_id")["line_gmv"].sum()
        amounts = sales_lines.groupby("order_id")["order_amount"].first()
        diff = (sums - amounts).abs()
        bad = diff[diff > tolerance]
        out.append(
            Invariant(
                id="inv.5.line_allocation",
                ok=bool(bad.empty),
                detail=(
                    f"{len(bad)} order(s) where line GMV does not add up to the order amount"
                    if len(bad)
                    else f"{len(diff)} order(s) reconcile exactly"
                ),
                impact={
                    "orders": int(len(diff)),
                    "max_abs_diff": stable(float(diff.max()), 4) if len(diff) else 0.0,
                    "examples": [str(x) for x in bad.index[:5]],
                },
            )
        )

    bad_values = scan_bad_floats(facts)
    out.append(
        Invariant(
            id="inv.7.no_nan",
            ok=not bad_values,
            detail=(
                f"{len(bad_values)} NaN/Infinity value(s) in facts"
                if bad_values
                else "no NaN or Infinity in facts"
            ),
            impact={"paths": bad_values[:20]} if bad_values else None,
        )
    )
    return out


def scan_bad_floats(node: Any, path: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(node, Mapping):
        for key, value in node.items():
            found.extend(scan_bad_floats(value, f"{path}.{key}" if path else str(key)))
    elif isinstance(node, (list, tuple)):
        for index, value in enumerate(node):
            found.extend(scan_bad_floats(value, f"{path}[{index}]"))
    elif isinstance(node, float) and (math.isnan(node) or math.isinf(node)):
        found.append(path or "<root>")
    return found


def failed(invariants: Sequence[Invariant]) -> list[Invariant]:
    return [item for item in invariants if not item.ok]


__all__ = ["TOLERANCE", "Invariant", "failed", "scan_bad_floats", "verify"]
