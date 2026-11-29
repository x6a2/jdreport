"""After-sales traps: the export stops before the story does.

A sales window can be read to the last day, but after-sales information lags
behind it: a customer asks for a return a week after delivery.  If the export
was pulled on 11-13 for a window ending 11-23, the last ten days of orders have
simply not had time to produce a return -- so a falling return rate at the end
of the window is an artefact, not an improvement.

The check is deliberately loud (it always fires when there are after-sales
rows), because the only defence is a stated limitation: the metrics carry
``estimated: true`` and the report prints a caveat.
"""

from __future__ import annotations

from datetime import date as _date
from datetime import timedelta

import pandas as pd

from ..engine import CheckContext, CheckResult


def _period_of_order(sales: pd.DataFrame, periods) -> pd.Series:
    mapping = {}
    for order_id, day in sales.groupby("order_id")["date"].min().items():
        day = day.date() if hasattr(day, "date") else day
        for period in periods:
            if period.contains(day):
                mapping[order_id] = period.id
                break
    return sales["order_id"].map(mapping)


def right_censor(ctx: CheckContext) -> CheckResult | None:
    sales = ctx.frame("sales")
    after = ctx.frame("aftersales")
    if sales.empty:
        return None
    if after is None or after.empty:
        # Without an after-sales export there is nothing to censor or to estimate;
        # reporting estimated=false here would claim a completeness we cannot check.
        return None
    horizon = int(ctx.profile.section("aftersales_vocab", "censor_horizon_days", default=15))
    alive = sales
    if "is_deleted" in alive.columns:
        alive = alive[~alive["is_deleted"].astype(bool)]
    export_cutoff = None
    if not after.empty and after["applied_at"].notna().any():
        export_cutoff = pd.to_datetime(after["applied_at"]).max().date()
    period_ids = _period_of_order(alive, ctx.periods)

    detail: list[dict[str, object]] = []
    estimated = False
    for period in ctx.periods:
        orders = alive[period_ids == period.id]
        if orders.empty:
            continue
        order_ids = set(orders["order_id"].unique())
        linked = after[after["order_id"].isin(order_ids)] if not after.empty else after
        applied = linked["applied_at"].dropna() if not linked.empty else pd.Series(dtype="datetime64[ns]")
        cutoff = (export_cutoff.isoformat() if export_cutoff else
                  (applied.max().date().isoformat() if len(applied) else None))
        horizon_end = None
        gap_days = None
        coverage_days = None
        if cutoff:
            gap_days = (period.end - _date.fromisoformat(cutoff)).days
            # The question is not "how far past the window did we export" but "did the
            # export wait long enough for an order placed on the last day to come back".
            coverage_days = (_date.fromisoformat(cutoff) - period.end).days
            horizon_end = (period.end + timedelta(days=horizon)).isoformat()
            if coverage_days < horizon:
                estimated = True

        vocab = ctx.profile.section("status_vocab", default={}) or {}
        incomplete_values = [str(v) for v in (vocab.get("in_flight") or []) + (vocab.get("not_yet_received") or [])]
        # ``status`` is the canonical label by the time the checks run, while the
        # vocabulary lists the raw export strings; accept both so the proxy works
        # whether the frame was cleaned or is a hand-built one.
        statuses = orders.groupby("order_id")["status"].first()
        incomplete_mask = pd.Series(False, index=statuses.index)
        if incomplete_values:
            incomplete_mask |= statuses.isin(incomplete_values)
        incomplete_mask |= statuses == "in_flight"
        incomplete = int(incomplete_mask.sum())
        detail.append(
            {
                "period": period.id,
                "window_end": period.end.isoformat(),
                "aftersales_cutoff": cutoff,
                "horizon_end": horizon_end,
                "gap_days": gap_days,
                "coverage_days": coverage_days,
                "horizon_days": horizon,
                "estimated": bool(cutoff and coverage_days is not None and coverage_days < horizon),
                "orders": int(len(order_ids)),
                "aftersales_linked": int(linked["service_id"].nunique()) if not linked.empty else 0,
                "incomplete_orders": incomplete,
                "incomplete_share": round(incomplete / len(order_ids), 4) if order_ids else 0.0,
            }
        )
    if not detail:
        return None
    return CheckResult(
        id="trap.aftersales_right_censor",
        level="warn",
        action="note",
        message=(
            "after-sales exports stop before the sales window does; return metrics for "
            "late-window orders are right-censored"
        ),
        impact={
            "estimated": estimated,
            "horizon_days": horizon,
            "periods": detail,
        },
    )


def orphan_services(ctx: CheckContext) -> CheckResult | None:
    """After-sales rows that no live order can be joined to.

    Three different things hide behind "orphan": a service on an order that was
    deleted in the export (expected — that order carries no GMV any more), a
    service raised after the sales window closed (expected — the export runs
    longer), and a service for an order id that simply is not in the file
    (unexpected).  Only the last one deserves a review, so they are counted
    separately instead of being lumped into one alarming number.
    """
    sales = ctx.frame("sales")
    after = ctx.frame("aftersales")
    if sales.empty or after.empty or "order_id" not in after:
        return None

    known = set(sales["order_id"].dropna())
    deleted_ids: set[str] = set()
    if "is_deleted" in sales.columns:
        deleted_ids = set(sales.loc[sales["is_deleted"].astype(bool), "order_id"].dropna())

    window_end = max(period.end for period in ctx.periods) if ctx.periods else None
    applied = pd.to_datetime(after["applied_at"], errors="coerce")
    outside_mask = pd.Series(False, index=after.index)
    if window_end is not None and applied.notna().any():
        outside_mask = applied.dt.date > window_end
    unlinked = ~after["order_id"].isin(known)
    outside = after[unlinked & outside_mask]
    on_deleted = after[after["order_id"].isin(deleted_ids)]
    unknown = after[unlinked & ~outside_mask]

    if unknown.empty:
        rows = int(len(on_deleted) + len(outside))
        if rows == 0:
            return None
        parts = []
        if len(on_deleted):
            parts.append(f"{len(on_deleted)} on deleted orders")
        if len(outside):
            parts.append(f"{len(outside)} raised after the window closed")
        return CheckResult(
            id="aftersales.orphan_services",
            level="info",
            action="none",
            message=(
                f"{rows} after-sales row(s) cannot be joined to a live order ("
                + ", ".join(parts)
                + "); they are excluded from after-sales metrics, which is expected"
            ),
            impact={
                "rows": rows,
                "rows_deleted_orders": int(len(on_deleted)),
                "rows_outside_window": int(len(outside)),
                "rows_unknown": 0,
            },
        )

    return CheckResult(
        id="aftersales.orphan_services",
        level="warn",
        action="review",
        message=(
            f"{len(unknown)} after-sales row(s) reference an order id that is not in the sales "
            "data at all; they are excluded from after-sales metrics"
        ),
        impact={
            "rows": int(len(unknown)),
            "orders": int(unknown["order_id"].nunique()),
            "rows_deleted_orders": int(len(on_deleted)),
            "rows_outside_window": int(len(outside)),
        },
        details={"sample": sorted(str(x) for x in unknown["service_id"].dropna().unique())[:5]},
    )


def duplicate_services(ctx: CheckContext) -> CheckResult | None:
    after = ctx.frame("aftersales")
    if after.empty:
        return None
    duplicated = after[after.duplicated("service_id", keep=False)]
    if duplicated.empty:
        return None
    return CheckResult(
        id="aftersales.duplicate_services",
        level="warn",
        action="drop",
        message=f"{len(duplicated)} row(s) repeat a service id; only the first occurrence is kept",
        impact={"rows": int(len(duplicated)), "ids": int(duplicated["service_id"].nunique())},
    )


RULES = [right_censor, orphan_services, duplicate_services]
