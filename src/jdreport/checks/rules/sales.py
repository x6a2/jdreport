"""Sales-table traps: the five things a JD order export does to you."""

from __future__ import annotations

import re

import pandas as pd

from ..engine import CheckContext, CheckResult

NOISE_RE = re.compile(r"[\d.]+\s*[（(].*?[）)]")


def _gmv(df: pd.DataFrame) -> float:
    if df.empty or "line_gmv" not in df.columns:
        return 0.0
    return float(df["line_gmv"].sum())


def dup_day_across_files(ctx: CheckContext) -> CheckResult | None:
    overlaps = ctx.dedup.overlaps
    if not overlaps:
        return None
    dropped = ctx.dedup.dropped_overlaps
    flagged = ctx.dedup.flagged_overlaps
    rows = sum(sum(o.dropped.values()) for o in dropped)
    frame = ctx.frame("sales")
    total_orders = int(frame["order_id"].nunique()) if not frame.empty else 0
    share = rows / (len(frame) + rows) if (len(frame) + rows) else 0.0
    level = "warn"
    action = "drop" if dropped else "review"
    return CheckResult(
        id="trap.dup_day_across_files",
        level=level,
        action=action,
        message=(
            f"{len(overlaps)} calendar day(s) appear in more than one file; "
            f"{rows} identical row(s) were dropped from the earlier export"
        ),
        impact={
            "overlap_days": len(overlaps),
            "rows_dropped": rows,
            "rows_remaining": int(len(frame)),
            "row_share": round(share, 4),
            "orders_after": total_orders,
        },
        details={
            "overlaps": [o.as_dict() for o in overlaps],
            "review_only": len(flagged),
        },
    )


def multi_sku_amount_dup(ctx: CheckContext) -> CheckResult | None:
    frame = ctx.frame("sales")
    if frame.empty or "line_count" not in frame.columns:
        return None
    multi = frame[frame["line_count"] > 1]
    if multi.empty:
        return None
    orders = multi.groupby("order_id")["order_amount"].first()
    line_sum = float(multi["order_amount"].sum())
    distinct = float(orders.sum())
    duplicated = line_sum - distinct
    return CheckResult(
        id="trap.multi_sku_amount_dup",
        level="info",
        action="note",
        message=(
            f"{len(orders)} order(s) span several rows and repeat the order amount on each row; "
            f"summing rows instead of orders would overstate GMV by {duplicated:.2f}"
        ),
        impact={
            "orders": int(len(orders)),
            "rows": int(len(multi)),
            "gmv_if_summed_by_row": round(line_sum, 2),
            "gmv_by_order": round(distinct, 2),
            "overstatement": round(duplicated, 2),
        },
    )


def numeric_with_text(ctx: CheckContext) -> CheckResult | None:
    hits = 0
    files: list[dict[str, object]] = []
    for table in ctx.tables_for("sales"):
        for row in table.rows:
            for cell in row:
                if isinstance(cell, str) and NOISE_RE.search(cell):
                    hits += 1
        if hits:
            files.append({"file": table.filename, "cells": hits})
    if not hits:
        return None
    repaired = int(ctx.stats.get("sales").money_repaired if ctx.stats.get("sales") else 0)
    # Only mapped money columns are parsed, so a match in a free-text column is
    # reported as ignored rather than as a repair that did not happen.
    ignored = max(hits - repaired, 0)
    return CheckResult(
        id="trap.numeric_with_text",
        level="warn" if repaired else "info",
        action="note",
        message=(
            f"{repaired} amount cell(s) carried a parenthetical note; the note was stripped and "
            f"the number kept. {ignored} other cell(s) match the same shape but are not amounts, "
            "so they are left untouched"
            if ignored
            else f"{repaired} amount cell(s) carried a parenthetical note; the note was stripped "
            "and the number kept"
        ),
        impact={"cells": hits, "cells_repaired": repaired, "cells_ignored": ignored, "files": files},
        details={"pattern": NOISE_RE.pattern},
    )


def deleted_status_prefix(ctx: CheckContext) -> CheckResult | None:
    frame = ctx.frame("sales")
    if frame.empty or "is_deleted" not in frame.columns:
        return None
    deleted = frame[frame["is_deleted"].astype(bool)]
    if deleted.empty:
        return None
    zero = int((deleted["order_amount"].fillna(0) == 0).sum())
    kept = frame[~frame["is_deleted"].astype(bool)]
    zero_share = zero / len(deleted)
    return CheckResult(
        id="trap.deleted_status_prefix",
        level="info",
        action="drop",
        message=(
            f"{len(deleted)} row(s) carry a deletion marker in the status column; "
            f"they are excluded from GMV ({zero} of them also have a zero amount)"
        ),
        impact={
            "rows": int(len(deleted)),
            "row_share": round(len(deleted) / len(frame), 4),
            "zero_amount_rows": zero,
            "zero_amount_share": round(zero_share, 4),
            "orders_remaining": int(kept["order_id"].nunique()) if not kept.empty else 0,
        },
        details={"sample_statuses": sorted(deleted["status_raw"].dropna().unique())[:8]},
    )


def header_offset(ctx: CheckContext) -> CheckResult | None:
    offset: list[dict[str, object]] = []
    for slot, tables in ctx.tables.items():
        for table in tables:
            if table.header_row > 1:
                offset.append(
                    {
                        "file": table.filename,
                        "slot": slot,
                        "header_row": table.header_row,
                        "columns": len(table.columns),
                        "unnamed": [c for c in table.columns if c.startswith("unnamed_")],
                        "scores": [{"row": i + 1, "matches": s} for i, s in table.header_scores],
                    }
                )
    if not offset:
        return None
    return CheckResult(
        id="trap.header_offset",
        level="warn",
        action="note",
        message=(
            f"{len(offset)} file(s) do not start with the column names; the header was located "
            "by matching known column names in the first rows"
        ),
        impact={"files": len(offset), "files_detail": offset},
    )


RULES = [dup_day_across_files, multi_sku_amount_dup, numeric_with_text, deleted_status_prefix, header_offset]
