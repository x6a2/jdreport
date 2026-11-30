"""The fact-only HTML report.

Three rules, all from HANDOFF §7:

* **Facts here, judgements elsewhere.**  Sections 08 and 10 are judgements, so
  they render as ``<section data-judge="ch08">`` with an empty ``data-slot``
  and a note.  Nothing in this module writes a sentence that contains a cause,
  a trade-off or a recommendation.
* **One template per language.**  Chinese and English prose differ in ways a
  translation table cannot express, so there are two templates that share the
  same CSS, this same context, and nothing else.
* **The report does not calculate.**  Every number arrives pre-computed in
  ``facts.json``; this module formats and arranges.  If a table here needs a
  value that is not in facts, the fix belongs upstream in ``metrics``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .. import TEMPLATES_DIR
from ..metrics.quality import worst_columns
from .formatting import DASH, Fmt

LOCALES = ("zh-CN", "en-US")


def _period_labels(facts: Mapping[str, Any], locale: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for period in facts.get("periods", []):
        label = period.get("label")
        if isinstance(label, dict):
            out[str(period["id"])] = str(label.get(locale) or label.get("en-US") or period["id"])
        else:
            out[str(period["id"])] = str(label or period["id"])
    return out


def _row(
    label: str,
    left: Any,
    right: Any,
    *,
    fmt: Callable[[Any], str] | None = None,
    change: Mapping[str, str] | None = None,
    note: str = "",
) -> dict[str, Any]:
    """One table row.

    Values may arrive already formatted (the row builders do that, so each
    column can pick its own formatter) or raw with ``fmt`` alongside.  Both are
    accepted because mixing the two styles silently double-formats numbers,
    which is exactly the kind of bug a report cannot afford.
    """

    def render(value: Any) -> str:
        if isinstance(value, str):
            return value
        return fmt(value) if fmt else str(value)

    return {
        "label": label,
        "p1": render(left),
        "p2": render(right),
        "change": change or {"text": DASH, "cls": "flat"},
        "note": note,
    }


def _delta_change(facts: Mapping[str, Any], field: str, fmt: Fmt) -> dict[str, str]:
    return fmt.change((facts.get("deltas") or {}).get(field))


def _sales_rows(facts: Mapping[str, Any], prev: str, cur: str, fmt: Fmt) -> list[dict[str, Any]]:
    left = ((facts.get("metrics") or {}).get(prev) or {}).get("sales") or {}
    right = ((facts.get("metrics") or {}).get(cur) or {}).get("sales") or {}

    def row(label: str, field: str, render: Callable[[Any], str], delta: str | None = None):
        return _row(
            label,
            render(left.get(field)),
            render(right.get(field)),
            fmt=render,
            change=_delta_change(facts, delta, fmt) if delta else None,
        )

    return [
        row("gmv", "gmv", fmt.money, "gmv"),
        row("gmv_daily", "gmv_daily", fmt.money, "gmv_daily"),
        row("orders", "orders", fmt.int, "orders"),
        row("orders_daily", "orders_daily", fmt.number),
        row("units", "units", fmt.int, "units"),
        row("aov", "aov", fmt.money, "aov"),
        row("asp", "asp", fmt.money, "asp"),
        row("recv", "recv", fmt.money),
        row("valid_orders", "valid_orders", fmt.int),
        row("valid_gmv", "valid_gmv", fmt.money),
        row("cancel_rate", "cancel_rate", fmt.pct),
        row("discount_rate", "discount_rate", fmt.pct),
        row("buyers", "buyers", fmt.int),
        row("repeat_rate", "repeat_rate", fmt.pct),
        row("arpo", "arpo", fmt.money),
    ]


def _structure_rows(facts: Mapping[str, Any], prev: str, cur: str, fmt: Fmt) -> list[dict[str, Any]]:
    left = ((facts.get("metrics") or {}).get(prev) or {}).get("structure") or {}
    right = ((facts.get("metrics") or {}).get(cur) or {}).get("structure") or {}
    rows = []
    for label, field, render in (
        ("sku_count", "sku_count", fmt.int),
        ("variant_count", "variant_count", fmt.int),
        ("top1pct_gmv", "top1pct_gmv", fmt.pct),
        ("top10pct_gmv", "top10pct_gmv", fmt.pct),
        ("top10_sku_gmv", "top10_sku_gmv", fmt.money),
        ("new_sku_gmv_share", "new_sku_gmv_share", fmt.pct),
        ("churned_sku_share", "churned_sku_share", fmt.pct),
    ):
        rows.append(_row(label, render(left.get(field)), render(right.get(field)), fmt=render))
    return rows


def _with_other(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Keep the head of a long dimension and fold the tail into one 其他 row.

    The facts carry every model the shop sold; a report that prints 677 table rows
    is not a report.  The folded row keeps GMV and share additive, so the section
    still adds up to the period.
    """
    head = list(rows[:limit])
    rest = rows[limit:]
    if not rest:
        return head
    other = {
        "key": "__other__",
        "label": f"其他（{len(rest)} 项）",
        "gmv": sum(float(row.get("gmv") or 0.0) for row in rest),
        "gmv_share": sum(float(row.get("gmv_share") or 0.0) for row in rest),
        "units": sum(float(row.get("units") or 0.0) for row in rest),
        "orders": sum(float(row.get("orders") or 0.0) for row in rest),
        "skus": sum(float(row.get("skus") or 0.0) for row in rest),
    }
    return [*head, other]


def _dimension_rows(
    facts: Mapping[str, Any], prev: str, cur: str, name: str, fmt: Fmt, limit: int | None = None
) -> list[dict[str, Any]]:
    left = {str(row.get("key")): row for row in ((facts.get("dimensions") or {}).get(prev) or {}).get(name) or []}
    right_rows = ((facts.get("dimensions") or {}).get(cur) or {}).get(name) or []
    if limit and len(right_rows) > limit:
        right_rows = _with_other(right_rows, limit)
        left = _with_other(list(left.values()), limit) if left else left
        left = {str(row.get("key")): row for row in left}
    rows: list[dict[str, Any]] = []
    for row in right_rows[:limit] if limit else right_rows:
        key = str(row.get("key"))
        before = left.get(key) or {}
        rows.append(
            {
                "label": row.get("label") or key,
                "gmv": fmt.money(row.get("gmv")),
                "share": fmt.pct(row.get("gmv_share")),
                "units": fmt.int(row.get("units")),
                "orders": fmt.int(row.get("orders")),
                "aov": fmt.money(row.get("aov")),
                "prev_share": fmt.pct(before.get("gmv_share")),
            }
        )
    return rows


def _segment_rows(facts: Mapping[str, Any], cur: str, fmt: Fmt) -> list[dict[str, Any]]:
    rows = []
    for segment in (facts.get("segments") or {}).get(cur) or []:
        rows.append(
            {
                "label": segment.get("label"),
                "range": fmt.range(segment.get("start"), segment.get("end")),
                "days": fmt.int(segment.get("days")),
                "gmv": fmt.money(segment.get("gmv")),
                "gmv_daily": fmt.money(segment.get("gmv_daily")),
                "orders": fmt.int(segment.get("orders")),
                "aov": fmt.money(segment.get("aov")),
            }
        )
    return rows


def _retention_rows(facts: Mapping[str, Any], fmt: Fmt) -> list[dict[str, Any]]:
    retention = facts.get("retention") or {}
    if not retention or "_reason" in retention:
        return []
    pairs = (
        ("cross_period_return_rate", "pct"),
        ("previous_buyers", "int"),
        ("current_buyers", "int"),
        ("returning_buyers", "int"),
        ("new_buyers", "int"),
        ("new_buyer_share", "pct"),
        ("old_buyer_gmv", "money"),
        ("old_buyer_gmv_share", "pct"),
        ("old_aov", "money"),
        ("new_aov", "money"),
        ("aov_gap", "money"),
    )
    render = {"pct": fmt.pct, "int": fmt.int, "money": fmt.money}
    return [
        {"label": key, "value": render[kind](retention.get(key))}
        for key, kind in pairs
        if key in retention
    ]


def _aftersales_rows(facts: Mapping[str, Any], prev: str, cur: str, fmt: Fmt) -> list[dict[str, Any]]:
    left = (facts.get("aftersales") or {}).get(prev) or {}
    right = (facts.get("aftersales") or {}).get(cur) or {}
    pairs = (
        ("as_orders", "int"),
        ("as_rate", "pct"),
        ("physical_return_units", "int"),
        ("physical_return_rate", "pct"),
        ("refund_amt", "money"),
        ("refund_rate", "pct"),
        ("refund_per_order", "money"),
        ("as_cancel_rate", "pct"),
        ("auto_audit_rate", "pct"),
        ("lag_median_days", "days"),
        ("lag_3d_share", "pct"),
        ("flash_refund_share", "pct"),
    )
    render = {"pct": fmt.pct, "int": fmt.int, "money": fmt.money, "days": fmt.days}
    rows = []
    for key, kind in pairs:
        if key not in right and key not in left:
            continue
        rows.append(_row(key, render[kind](left.get(key)), render[kind](right.get(key)), fmt=render[kind]))
    return rows


def _lag_rows(facts: Mapping[str, Any], prev: str, cur: str, fmt: Fmt) -> list[dict[str, Any]]:
    left = {str(row.get("bin")): row for row in ((facts.get("aftersales") or {}).get(prev) or {}).get("lag_days") or []}
    right = ((facts.get("aftersales") or {}).get(cur) or {}).get("lag_days") or []
    return [
        {
            "label": row.get("bin"),
            "p1": fmt.pct((left.get(str(row.get("bin"))) or {}).get("share")),
            "p2": fmt.pct(row.get("share")),
            "services": fmt.int(row.get("services")),
        }
        for row in right
    ]


def _reason_rows(facts: Mapping[str, Any], prev: str, cur: str, fmt: Fmt) -> list[dict[str, Any]]:
    left = {str(row.get("reason")): row for row in ((facts.get("aftersales") or {}).get(prev) or {}).get("reason_share") or []}
    right = ((facts.get("aftersales") or {}).get(cur) or {}).get("reason_share") or []
    return [
        {
            "label": row.get("reason"),
            "p1": fmt.pct((left.get(str(row.get("reason"))) or {}).get("share")),
            "p2": fmt.pct(row.get("share")),
            "services": fmt.int(row.get("services")),
        }
        for row in right
    ]


def _variant_risk_rows(facts: Mapping[str, Any], prev: str, cur: str, fmt: Fmt) -> list[dict[str, Any]]:
    left = {str(row.get("variant")): row for row in ((facts.get("aftersales") or {}).get(prev) or {}).get("variant_aft_rate") or []}
    right = ((facts.get("aftersales") or {}).get(cur) or {}).get("variant_aft_rate") or []
    return [
        {
            "label": row.get("variant"),
            "p1": fmt.pct((left.get(str(row.get("variant"))) or {}).get("as_rate")),
            "p2": fmt.pct(row.get("as_rate")),
            "orders": fmt.int(row.get("orders")),
            "as_orders": fmt.int(row.get("as_orders")),
        }
        for row in right
    ]


def _check_rows(facts: Mapping[str, Any], fmt: Fmt) -> list[dict[str, Any]]:
    rows = []
    for check in facts.get("checks") or []:
        impact = check.get("impact") or {}
        parts = []
        for key, value in impact.items():
            if key == "sub_checks":
                # Comparability reports four sub-checks; naming the ones that
                # actually differ is the whole point of the finding.
                broken = [str(sub.get("sub_check")) for sub in value if not sub.get("comparable", True)]
                if broken:
                    parts.append(", ".join(broken))
                continue
            if key.endswith("_detail") or isinstance(value, (dict, list)):
                continue
            if isinstance(value, bool):
                parts.append(f"{key}={str(value).lower()}")
            elif isinstance(value, (int, float)):
                parts.append(f"{key}={value:g}" if isinstance(value, float) else f"{key}={value}")
        rows.append(
            {
                "id": check.get("id"),
                "level": check.get("level"),
                "action": check.get("action"),
                "impact": ", ".join(parts[:5]) or DASH,
                "message": check.get("message"),
                "confirmed": bool(check.get("confirmed_by_user")),
                "confirmed_at": check.get("confirmed_at") or "",
            }
        )
    return rows


def _censor_context(check: Mapping[str, Any], period_id: str) -> dict[str, Any]:
    """Flatten the right-censor finding to the period the report is about.

    The check keeps one row per period (each has its own cut-off); the banner
    talks about the current period, so those fields are lifted to the top and
    the per-period list is kept for anyone who wants the other one.
    """
    impact = dict(check.get("impact") or {})
    rows = impact.get("periods") or []
    current = next((row for row in rows if row.get("period") == period_id), rows[-1] if rows else {})
    for key, value in current.items():
        impact.setdefault(key, value)
    impact.update({key: current[key] for key in current if key == "period" or key not in impact})
    try:
        horizon = int(impact.get("horizon_days") or 15)
        coverage = int(impact.get("coverage_days") or 0)
        impact["coverage_missing_days"] = max(horizon - coverage, 0)
    except (TypeError, ValueError):
        impact["coverage_missing_days"] = None
    return impact


def _source_rows(manifest: Mapping[str, Any], fmt: Fmt) -> list[dict[str, Any]]:
    rows = []
    for source in manifest.get("sources") or []:
        rows.append(
            {
                "slot": source.get("slot"),
                "filename": source.get("filename"),
                "rows": fmt.int(source.get("rows")),
                "header_row": fmt.int(source.get("header_row")),
                "encrypted": bool(source.get("encrypted")),
                "sha256": str(source.get("sha256") or "")[:12],
            }
        )
    return rows


def _period_rows(facts: Mapping[str, Any], fmt: Fmt) -> list[dict[str, Any]]:
    rows = []
    for period in facts.get("periods") or []:
        rows.append(
            {
                "id": period.get("id"),
                "label": period.get("label"),
                "range": fmt.range(period.get("start"), period.get("end")),
                "days": fmt.int(period.get("days")),
                "promo_days": fmt.int(period.get("promo_days")),
                "holiday_days": fmt.int(period.get("holiday_days")),
            }
        )
    return rows


SKU_NAME_CHARS = 34


def _clip(text: Any, limit: int = SKU_NAME_CHARS) -> str:
    """Keep a SKU title readable in a table cell; the full title stays in `title`."""
    value = "" if text is None else str(text)
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _sku_rows(facts: Mapping[str, Any], cur: str, fmt: Fmt, limit: int = 10) -> list[dict[str, Any]]:
    """The ten SKUs that matter; the full list lives in appendix.xlsx.

    A shop with 2,150 SKUs cannot read a longer table, and a table nobody reads
    is worse than a shorter one plus a pointer to the whole list.
    """
    rows = ((facts.get("dimensions") or {}).get(cur) or {}).get("sku") or []
    out = []
    for row in rows[:limit]:
        out.append(
            {
                "sku": row.get("key"),
                "name": _clip(row.get("label")),
                "name_full": row.get("label"),
                "variant": row.get("variant") or DASH,
                "gmv": fmt.money(row.get("gmv")),
                "share": fmt.pct(row.get("gmv_share")),
                "units": fmt.int(row.get("units")),
                "orders": fmt.int(row.get("orders")),
            }
        )
    return out


def _cards(facts: Mapping[str, Any], cur: str, fmt: Fmt) -> list[dict[str, Any]]:
    sales = ((facts.get("metrics") or {}).get(cur) or {}).get("sales") or {}
    after = (facts.get("aftersales") or {}).get(cur) or {}
    return [
        {"key": "gmv", "value": fmt.money_short(sales.get("gmv")), "change": fmt.change((facts.get("deltas") or {}).get("gmv"))},
        {"key": "orders", "value": fmt.int(sales.get("orders")), "change": fmt.change((facts.get("deltas") or {}).get("orders"))},
        {"key": "aov", "value": fmt.money(sales.get("aov")), "change": fmt.change((facts.get("deltas") or {}).get("aov"))},
        {"key": "buyers", "value": fmt.int(sales.get("buyers")), "change": {"text": DASH, "cls": "flat"}},
        {"key": "as_rate", "value": fmt.pct(after.get("as_rate")), "change": fmt.change((facts.get("deltas") or {}).get("as_rate"))},
    ]


def _decomposition(facts: Mapping[str, Any], fmt: Fmt) -> dict[str, Any]:
    parts = (facts.get("deltas") or {}).get("decomposition") or {}
    if parts.get("interaction_pct") is None:
        return {"available": False, "gmv": DASH, "volume": DASH, "price": DASH, "interaction": DASH}
    return {
        "available": True,
        "gmv": fmt.pct(parts.get("gmv_pct"), 1, signed=True),
        "volume": fmt.pct(parts.get("volume_pct"), 1, signed=True),
        "price": fmt.pct(parts.get("price_pct"), 1, signed=True),
        "interaction": fmt.pct(parts.get("interaction_pct"), 1, signed=True),
    }


def _segment_note(facts: Mapping[str, Any], locale: str, zh: bool) -> str:
    """Say which periods actually have promo segments, and why some cells are blank."""
    labels = _period_labels(facts, locale)
    counts = {}
    for period in facts.get("periods") or []:
        ident = str(period["id"])
        counts[ident] = len((facts.get("segments") or {}).get(ident) or [])
    single = [labels[ident] for ident, count in counts.items() if count <= 1]
    multi = [labels[ident] for ident, count in counts.items() if count > 1]
    if zh:
        if single and multi:
            return (
                f"分段来自 {'、'.join(multi)}；{'、'.join(single)} 窗口内没有促销日，只有日常，故留空。"
                "分段天数不等，比较日均。"
            )
        return "分段天数不等，故比较日均。"
    if single and multi:
        return (
            f"Segments come from {', '.join(multi)}; {', '.join(single)} has no promo days and therefore no promo bar. "
            "Segments differ in length, so compare per-day values."
        )
    return "Segments differ in length, so compare per-day values."



def _captions(
    facts: Mapping[str, Any], fmt: Fmt, locale: str, charts: Sequence[Mapping[str, Any]]
) -> dict[str, dict[str, str]]:
    """Titles and one-line factual captions, per chart, per language."""
    zh = locale.lower().startswith("zh")
    by_id = {str(chart["id"]): chart for chart in charts}
    cur = str((facts.get("periods") or [{}])[-1].get("id"))
    _prev = str((facts.get("periods") or [{}])[0].get("id"))
    sales = ((facts.get("metrics") or {}).get(cur) or {}).get("sales") or {}
    series = (facts.get("series") or {}).get(cur) or {}
    peak = series.get("peak_day") or {}
    after = (facts.get("aftersales") or {}).get(cur) or {}
    top_variant = (((facts.get("dimensions") or {}).get(cur) or {}).get("variant") or [{}])[0]
    top_band = (((facts.get("dimensions") or {}).get(cur) or {}).get("price_band") or [{}])[0]
    top_reason = (after.get("reason_share") or [{}])[0]
    top_lag = max(after.get("lag_days") or [{"bin": DASH, "share": None}], key=lambda row: row.get("share") or 0)

    texts: dict[str, tuple[str, str]] = {
        "daily_gmv": (
            ("日 GMV", f"最高一天 {fmt.date(peak.get('date'))}，{fmt.money(peak.get('gmv'))}。")
            if zh
            else ("Daily GMV", f"Peak day {fmt.date(peak.get('date'))}: {fmt.money(peak.get('gmv'))}.")
        ),
        "daily_orders": (("日订单量", "按日订单数。") if zh else ("Daily orders", "Orders per day.")),
        "daily_aov": (("日客单价", "按日 AOV。") if zh else ("Daily AOV", "Average order value per day.")),
        "cumulative_gmv": (
            ("累计 GMV", f"期末累计 {fmt.money(sales.get('gmv'))}。")
            if zh
            else ("Cumulative GMV", f"Cumulative total: {fmt.money(sales.get('gmv'))}.")
        ),
        "segment_gmv": (
            (
                "分段日均 GMV",
                _segment_note(facts, locale, zh),
            )
            if zh
            else ("GMV per day by segment", _segment_note(facts, locale, zh))
        ),
        "hourly_gmv": (("时段结构", "各小时 GMV 占比。") if zh else ("Hourly structure", "Share of GMV by hour of day.")),
        "weekday_gmv": (("周内结构", "按星期的 GMV。") if zh else ("Weekday structure", "GMV by day of week.")),
        "variant_share": (
            ("适配机型占比", f"{top_variant.get('label')} 占 {fmt.pct(top_variant.get('gmv_share'))}。")
            if zh
            else ("Share by fitted model", f"{top_variant.get('label')} accounts for {fmt.pct(top_variant.get('gmv_share'))}.")
        ),
        "brand_share": (("品牌占比", "按品牌拆分 GMV。") if zh else ("Share by brand", "GMV by brand.")),
        "sku_pareto": (("SKU 集中度", "按 GMV 排序的累计占比曲线。") if zh else ("SKU concentration", "Cumulative share by GMV rank.")),
        "price_band_share": (
            ("价格带占比", f"{top_band.get('label')}占 {fmt.pct(top_band.get('gmv_share'))}。")
            if zh
            else ("Share by price band", f"{top_band.get('label')} accounts for {fmt.pct(top_band.get('gmv_share'))}.")
        ),
        "order_value_hist": (("订单金额分布", "按订单金额分箱的订单占比。") if zh else ("Order-value distribution", "Share of orders by order value.")),
        "aft_lag": (
            ("售后滞后分布", f"最常见区间 {top_lag.get('bin')} 天，占 {fmt.pct(top_lag.get('share'))}。")
            if zh
            else ("After-sales lag", f"Most common lag: {top_lag.get('bin')} days ({fmt.pct(top_lag.get('share'))}).")
        ),
        "aft_reason": (
            ("售后原因", f"最常见原因占 {fmt.pct(top_reason.get('share'))}。")
            if zh
            else ("After-sales reasons", f"Top reason accounts for {fmt.pct(top_reason.get('share'))}.")
        ),
        "aft_variant_rate": (("分机型售后率", "售后单数 ÷ 该机型订单数。") if zh else ("After-sales rate by model", "Services divided by orders of that model.")),
    }
    out: dict[str, dict[str, str]] = {}
    for chart_id in by_id:
        title, caption = texts[chart_id]
        out[chart_id] = {"title": title, "caption": caption}
    return out


def _note_text(notes: list[str], zh: bool) -> str:
    """Render quality notes as a sentence, not as the internal keys."""
    out = []
    for note in notes:
        if note.startswith("blank_rows:"):
            count = note.split(":", 1)[1]
            out.append(f"{count} 行为空" if zh else f"{count} blank")
        elif note == "single_value":
            out.append("只有一个取值" if zh else "single value")
        elif note == "high_cardinality":
            out.append("取值很分散" if zh else "high cardinality")
        else:
            out.append(note)
    return "、".join(out) if zh else ", ".join(out)


def _column_rows(facts: Mapping[str, Any], ident: str, fmt: Fmt, *, limit: int = 8) -> dict[str, list[dict[str, Any]]]:
    """The fields worth doubting first, per slot, with their frequency table."""
    block = ((facts.get("columns") or {}).get(ident) or {})
    out: dict[str, list[dict[str, Any]]] = {}
    for slot in ("sales", "aftersales"):
        rows = []
        for row in worst_columns(list(block.get(slot) or []), limit=limit):
            share = row.get("share")
            top = row.get("top") or []
            rows.append(
                {
                    "field": row.get("field"),
                    "share": fmt.pct(share) if isinstance(share, (int, float)) else fmt.text(None),
                    "distinct": row.get("distinct"),
                    "top": "、".join(f"{item['value']}×{item['count']}" for item in top[:3]),
                    "notes": _note_text(list(row.get("notes") or []), fmt.zh),
                }
            )
        out[slot] = rows
    return out


STATUS_LABEL = {"completed": ("已完成", "completed"), "cancelled": ("已取消", "cancelled"), "in_flight": ("在途", "in flight")}
MIX_LABEL = {
    "status": ("状态", "status"),
    "source": ("来源", "source"),
    "invoice_type": ("发票", "invoice"),
    "price_band": ("价格带", "price band"),
    "brand": ("品牌", "brand"),
    "expectation": ("售后诉求", "after-sales ask"),
}


def _mix_rows(facts: Mapping[str, Any], fmt: Fmt, locale: str) -> list[dict[str, Any]]:
    """Where the mix moved between the two periods, biggest move first."""
    zh = locale.startswith("zh")
    rows = []
    for item in ((facts.get("deltas") or {}).get("mix") or []):
        field = str(item.get("field"))
        label = MIX_LABEL.get(field)
        value = str(item.get("value"))
        if field == "status":
            pair = STATUS_LABEL.get(value)
            value = pair[0 if zh else 1] if pair else value
        delta = item.get("delta_pp")
        rows.append(
            {
                "field": (label[0 if zh else 1] if label else field),
                "value": value,
                "previous": fmt.pct(item.get("previous_share")),
                "current": fmt.pct(item.get("current_share")),
                "delta": f"{delta:+.1f} pp" if isinstance(delta, (int, float)) else fmt.text(None),
                "cls": "up" if isinstance(delta, (int, float)) and delta > 0 else "down" if isinstance(delta, (int, float)) and delta < 0 else "flat",
            }
        )
    return rows


def build_context(
    facts: dict[str, Any],
    manifest: Mapping[str, Any],
    charts: Sequence[Mapping[str, Any]],
    locale: str = "zh-CN",
) -> dict[str, Any]:
    fmt = Fmt(locale)
    labels = _period_labels(facts, locale)
    ids = [str(period["id"]) for period in facts.get("periods") or []]
    prev = ids[0] if ids else ""
    cur = ids[-1] if ids else ""
    by_section: dict[str, list[dict[str, Any]]] = {}
    captions = _captions(facts, fmt, locale, charts)
    for chart in charts:
        entry = dict(chart)
        entry.update(captions.get(str(chart["id"]), {"title": "", "caption": ""}))
        by_section.setdefault(str(chart["section"]), []).append(entry)
    estimated = any(
        check.get("id") == "trap.aftersales_right_censor" and (check.get("impact") or {}).get("estimated")
        for check in facts.get("checks") or []
    )
    censor = next(
        (check for check in facts.get("checks") or [] if check.get("id") == "trap.aftersales_right_censor"),
        {},
    )
    return {
        "f": fmt,
        "locale": locale,
        "facts": facts,
        "manifest": manifest,
        # The templates reach into these directly; exposing them under their own
        # names keeps the markup close to the JSON a reader can open beside it.
        "metrics": facts.get("metrics") or {},
        "series": facts.get("series") or {},
        "dimensions_data": facts.get("dimensions") or {},
        "segments_data": facts.get("segments") or {},
        "aftersales_data": facts.get("aftersales") or {},
        "retention_data": facts.get("retention") or {},
        "deltas": facts.get("deltas") or {},
        "periods": list(facts.get("periods") or []),
        # A one-period run has no "previous" column; printing it twice (P1 | P1)
        # makes a reader distrust the whole table.
        "single": len(ids) == 1,
        "labels": labels,
        "prev": prev,
        "cur": cur,
        "cards": _cards(facts, cur, fmt),
        "decomposition": _decomposition(facts, fmt),
        "sales_rows": _sales_rows(facts, prev, cur, fmt),
        "structure_rows": _structure_rows(facts, prev, cur, fmt),
        "variant_rows": _dimension_rows(facts, prev, cur, "variant", fmt, limit=12),
        "brand_rows": _dimension_rows(facts, prev, cur, "brand", fmt, limit=8),
        "band_rows": _dimension_rows(facts, prev, cur, "price_band", fmt, limit=8),
        "sku_rows": _sku_rows(facts, cur, fmt),
        "segment_rows": _segment_rows(facts, cur, fmt),
        "retention_rows": _retention_rows(facts, fmt),
        "aftersales_rows": _aftersales_rows(facts, prev, cur, fmt),
        "lag_rows": _lag_rows(facts, prev, cur, fmt),
        "reason_rows": _reason_rows(facts, prev, cur, fmt),
        "variant_risk_rows": _variant_risk_rows(facts, prev, cur, fmt),
        "check_rows": _check_rows(facts, fmt),
        "source_rows": _source_rows(manifest, fmt),
        "period_rows": _period_rows(facts, fmt),
        "nulls": facts.get("nulls") or [],
        "invariants": facts.get("invariants") or [],
        "charts": by_section,
        "mix_rows": _mix_rows(facts, fmt, locale),
        "column_rows": _column_rows(facts, cur, fmt) if facts.get("columns") else {"sales": [], "aftersales": []},
        "chart_total": len(charts),
        "estimated": estimated,
        "censor": _censor_context(censor, cur),
        "generated_at": manifest.get("generated_at") or "",
        "dimensions": facts.get("meta", {}).get("dimension_order") or [],
    }


def render_report(
    facts: dict[str, Any],
    manifest: Mapping[str, Any],
    charts: Sequence[Mapping[str, Any]],
    out_path: Path,
    locale: str = "zh-CN",
) -> Path:
    if locale not in LOCALES:
        raise ValueError(f"unsupported locale {locale!r}; expected one of {LOCALES}")
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(("html", "j2")),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template = env.get_template(f"report.{locale}.html.j2")
    context = build_context(facts, manifest, charts, locale)
    html = template.render(**context)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    return out_path


__all__ = ["LOCALES", "build_context", "render_report"]
