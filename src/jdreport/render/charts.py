"""The fifteen charts.

Charts read ``facts.json`` and nothing else.  That rule is the reason this
module imports no pandas frame and no pipeline object: if a chart needed the
cleaned rows it would be free to disagree with the tables beside it.

Everything is written at a fixed DPI with fixed figure sizes and no timestamps,
so two runs on the same machine produce byte-identical PNGs and the report can
be diffed.

Only the period colours carry meaning: the earlier period is grey
(``#A7B0BE``), the later one is blue (``#3D6BFF``).  No other chart uses blue.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib import font_manager

P1_COLOR = "#A7B0BE"
P2_COLOR = "#3D6BFF"
INK = "#1D2433"
MUTED = "#6B7280"
GRID = "#E5E7EB"
DPI = 150
FIGSIZE = (7.4, 3.4)
FONT_CANDIDATES = ("Noto Sans SC", "Microsoft YaHei", "SimHei", "DejaVu Sans")


def _pick_font(candidates: tuple[str, ...] = FONT_CANDIDATES) -> str:
    """The bundled font if we ship one, else the first system family with a
    regular weight.

    Noto Sans SC installs as a *variable* font on this machine and matplotlib
    registers only one instance of it (weight 100 here), so asking for it by
    name silently renders hairline text.  ``jdreport.fonts`` handles both cases:
    a pinned static instance from ``assets/fonts``, or a family whose weight is
    really available.
    """
    from .. import fonts

    chosen = fonts.chart_family()
    if chosen:
        return chosen
    available: dict[str, set[int]] = {}
    for entry in font_manager.fontManager.ttflist:
        available.setdefault(entry.name, set()).add(int(entry.weight or 400))
    for name in candidates:
        weights = available.get(name) or set()
        if any(300 <= weight <= 500 for weight in weights):
            return name
    return candidates[-1]

#: id, section of the report, file stem.  Order is the reading order.
CHART_SPECS: tuple[tuple[str, str, str], ...] = (
    ("daily_gmv", "ch03", "01_daily_gmv"),
    ("daily_orders", "ch03", "02_daily_orders"),
    ("daily_aov", "ch03", "03_daily_aov"),
    ("cumulative_gmv", "ch03", "04_cumulative_gmv"),
    ("segment_gmv", "ch03", "05_segment_gmv"),
    ("hourly_gmv", "ch03", "06_hourly_gmv"),
    ("weekday_gmv", "ch03", "07_weekday_gmv"),
    ("variant_share", "ch04", "08_variant_share"),
    ("brand_share", "ch04", "09_brand_share"),
    ("sku_pareto", "ch04", "10_sku_pareto"),
    ("price_band_share", "ch05", "11_price_band_share"),
    ("order_value_hist", "ch05", "12_order_value_hist"),
    ("aft_lag", "ch07", "13_aft_lag"),
    ("aft_reason", "ch07", "14_aft_reason"),
    ("aft_variant_rate", "ch07", "15_aft_variant_rate"),
)


def _configure() -> None:
    plt.rcParams.update(
        {
            "font.sans-serif": [_pick_font(), *FONT_CANDIDATES],
            "font.family": "sans-serif",
            "font.weight": "normal",
            "axes.unicode_minus": False,
            "figure.dpi": DPI,
            "savefig.dpi": DPI,
            "figure.facecolor": "white",
            "axes.facecolor": "white",
            "axes.edgecolor": GRID,
            "axes.labelcolor": MUTED,
            "axes.titlesize": 10,
            "axes.labelsize": 9,
            "xtick.labelsize": 8,
            "ytick.labelsize": 8,
            "xtick.color": MUTED,
            "ytick.color": MUTED,
            "grid.color": GRID,
            "grid.linewidth": 0.8,
            "legend.frameon": False,
            "legend.fontsize": 8,
            "lines.linewidth": 1.8,
        }
    )


def _periods(facts: dict[str, Any]) -> list[str]:
    return [str(period["id"]) for period in facts.get("periods", [])]


def _color(index: int) -> str:
    return P1_COLOR if index == 0 else P2_COLOR


def _label(facts: dict[str, Any], ident: str, locale: str) -> str:
    for period in facts.get("periods", []):
        if str(period["id"]) == ident:
            label = period.get("label")
            if isinstance(label, dict):
                return str(label.get(locale) or label.get("en-US") or ident)
            return str(label or ident)
    return ident


def _series(facts: dict[str, Any], ident: str) -> dict[str, Any]:
    return (facts.get("series") or {}).get(ident) or {}


def _dimension(facts: dict[str, Any], ident: str, name: str) -> list[dict[str, Any]]:
    return ((facts.get("dimensions") or {}).get(ident) or {}).get(name) or []


def _clean(values: Iterable[Any]) -> list[float]:
    out: list[float] = []
    for value in values:
        if value is None:
            out.append(math.nan)
        else:
            out.append(float(value))
    return out


def _axes(ax: plt.Axes, ylabel: str, *, grid_axis: str = "y") -> None:
    ax.set_ylabel(ylabel, color=MUTED)
    ax.grid(True, axis=grid_axis, linestyle="-", linewidth=0.8, color=GRID)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)


def _money_axis(ax: plt.Axes) -> None:
    for label in ax.get_yticklabels():
        label.set_text(_compact(float(label.get_text().replace(",", "") or 0)))


def _compact(value: float) -> str:
    if value >= 1e8:
        return f"{value / 1e8:.0f}亿"
    if value >= 1e4:
        return f"{value / 1e4:.0f}万"
    return f"{value:,.0f}"


def _day(value: Any) -> datetime:
    text = str(value)[:10]
    return datetime.strptime(text, "%Y-%m-%d")


def _date_ticks(ax: plt.Axes, dates: Sequence[str] | None = None) -> None:
    """A real date axis.

    Plotting day *index* would put two adjacent periods on top of each other:
    the grey P1 line would be squeezed into the blue P2 window and the chart
    would claim both periods cover the same days.  Dates keep them where they
    belong.
    """
    ax.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=3, maxticks=7))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))


# -- individual charts ----------------------------------------------------


def _line_by_period(
    facts: dict[str, Any],
    ax: plt.Axes,
    field: str,
    locale: str,
    *,
    cumulative: bool = False,
) -> None:
    for index, ident in enumerate(_periods(facts)):
        daily = _series(facts, ident).get("daily") or []
        if not daily:
            continue
        values = [float(day.get(field) or 0.0) for day in daily]
        if cumulative:
            running: list[float] = []
            total = 0.0
            for value in values:
                total += value
                running.append(total)
            values = running
        ax.plot(
            [_day(day.get("date")) for day in daily],
            values,
            color=_color(index),
            label=_label(facts, ident, locale),
            linewidth=1.6,
        )
    _axes(ax, "GMV" if cumulative else field.replace("_", " ").title())
    _date_ticks(ax)
    ax.legend(loc="upper left")


def _grouped_bars(
    ax: plt.Axes,
    keys: Sequence[str],
    values: dict[str, list[float]],
    labels: dict[str, str],
    locale: str,
    *,
    horizontal: bool = False,
) -> None:
    count = len(values)
    width = 0.8 / max(1, count)
    positions = list(range(len(keys)))
    for index, (ident, series) in enumerate(values.items()):
        offsets = [pos - 0.4 + width * (index + 0.5) for pos in positions]
        if horizontal:
            ax.barh(offsets, series, height=width, color=_color(index), label=labels[ident])
        else:
            ax.bar(offsets, series, width=width, color=_color(index), label=labels[ident])
    if horizontal:
        ax.set_yticks(positions)
        ax.set_yticklabels(keys)
        ax.invert_yaxis()
    else:
        ax.set_xticks(positions)
        ax.set_xticklabels(keys, rotation=0)
    ax.legend(loc="best")


def _draw_daily_gmv(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    _line_by_period(facts, ax, "gmv", locale)


def _draw_daily_orders(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    _line_by_period(facts, ax, "orders", locale)


def _draw_daily_aov(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    for index, ident in enumerate(_periods(facts)):
        daily = _series(facts, ident).get("daily") or []
        if not daily:
            continue
        ax.plot(
            [_day(day.get("date")) for day in daily],
            _clean(day.get("aov") for day in daily),
            color=_color(index),
            label=_label(facts, ident, locale),
            linewidth=1.6,
        )
    _axes(ax, "AOV")
    _date_ticks(ax)
    ax.legend(loc="upper left")


def _draw_cumulative_gmv(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    _line_by_period(facts, ax, "gmv", locale, cumulative=True)


def _union_order(per_period: list[list[str]]) -> list[str]:
    """Category order for grouped bars: the current period first, then the rest.

    Taking "whichever period has the most rows" silently drops categories that
    only exist in the other period, and leaves the axis ordered by the *older*
    period while the caption quotes the newer one.  Union, newest first.
    """
    order: list[str] = []
    for keys in reversed(per_period):
        for key in keys:
            if key not in order:
                order.append(key)
    return order


def _draw_segment_gmv(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    ids = _periods(facts)
    labels = {ident: _label(facts, ident, locale) for ident in ids}
    segments = {ident: (facts.get("segments") or {}).get(ident) or [] for ident in ids}
    order = _union_order([[str(seg.get("label")) for seg in segments[ident]] for ident in ids])
    if not order:
        return
    values: dict[str, list[float]] = {}
    for ident in ids:
        lookup = {str(seg.get("label")): float(seg.get("gmv_daily") or 0.0) for seg in segments[ident]}
        # A segment a period does not have must be blank, not a zero-height bar:
        # "no promo period" and "promo with no sales" are different statements.
        values[ident] = [lookup.get(key, float("nan")) for key in order]
    _grouped_bars(ax, order, values, labels, locale=locale)
    _axes(ax, "GMV / day")


def _draw_hourly_gmv(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    ids = _periods(facts)
    labels = {ident: _label(facts, ident, locale) for ident in ids}
    for index, ident in enumerate(ids):
        series = [float(row.get("gmv") or 0.0) for row in _series(facts, ident).get("hourly") or []]
        if not series:
            continue
        total = sum(series) or 1.0
        ax.plot(range(len(series)), [v / total for v in series], color=_color(index), label=labels[ident], linewidth=1.6)
    _axes(ax, "share of GMV")
    ax.set_xticks(range(0, 24, 3))
    ax.set_xticklabels([f"{hour:02d}" for hour in range(0, 24, 3)])
    ax.legend(loc="upper left")


def _draw_weekday_gmv(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    ids = _periods(facts)
    labels = {ident: _label(facts, ident, locale) for ident in ids}
    rows = {ident: _series(facts, ident).get("weekday") or [] for ident in ids}
    order = _union_order([[str(row.get("label")) for row in rows[ident]] for ident in ids])
    if not order:
        return
    values: dict[str, list[float]] = {}
    for ident in ids:
        lookup = {str(row.get("label")): float(row.get("gmv") or 0.0) for row in rows[ident]}
        values[ident] = [lookup.get(key, 0.0) for key in order]
    _grouped_bars(ax, order, values, labels, locale=locale)
    _axes(ax, "GMV")


MAX_BARS = 12


def _share_bars(facts: dict[str, Any], ax: plt.Axes, locale: str, dimension: str) -> None:
    """Twelve categories and an 其他 bar.

    A phone-case shop has hundreds of models; drawing all of them produces a
    hairball whose labels overlap.  The twelve drawn are the twelve the table
    beside the chart lists, so the two agree.
    """
    ids = _periods(facts)
    if not ids:
        return
    labels = {ident: _label(facts, ident, locale) for ident in ids}
    rows = {ident: _dimension(facts, ident, dimension) for ident in ids}
    top = [str(row.get("label")) for row in rows[ids[-1]][:MAX_BARS] if row.get("label")]
    if not top:
        return
    tail = any(len(rows[ident]) > len(top) for ident in ids)
    order = [*top, "其他"] if tail else list(top)
    values: dict[str, list[float]] = {}
    for ident in ids:
        lookup = {str(row.get("label")): float(row.get("gmv_share") or 0.0) for row in rows[ident]}
        kept = [lookup.get(key, 0.0) for key in top]
        if tail:
            total = sum(float(row.get("gmv_share") or 0.0) for row in rows[ident])
            kept.append(max(0.0, total - sum(kept)))
        values[ident] = kept
    horizontal = len(order) > 6
    _grouped_bars(ax, order, values, labels, locale=locale, horizontal=horizontal)
    if horizontal:
        # Long model names read left-to-right; the value axis is the x axis.
        _axes(ax, "", grid_axis="x")
        ax.set_xlabel("share of GMV", color=MUTED)
        ax.xaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0, decimals=0))
        ax.tick_params(axis="y", labelsize=8)
    else:
        _axes(ax, "share of GMV")
        ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0, decimals=0))


def _draw_variant_share(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    _share_bars(facts, ax, locale, "variant")


def _draw_brand_share(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    _share_bars(facts, ax, locale, "brand")


def _draw_price_band_share(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    _share_bars(facts, ax, locale, "price_band")


def _draw_sku_pareto(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    for index, ident in enumerate(_periods(facts)):
        rows = _dimension(facts, ident, "sku")
        if not rows:
            continue
        shares = sorted((float(row.get("gmv_share") or 0.0) for row in rows), reverse=True)
        running: list[float] = []
        total = 0.0
        for share in shares:
            total += share
            running.append(total)
        ax.plot(
            range(1, len(running) + 1),
            running,
            color=_color(index),
            marker="o",
            markersize=3,
            label=_label(facts, ident, locale),
        )
    _axes(ax, "cumulative share of GMV")
    ax.set_xlabel("SKU rank", color=MUTED)
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0, decimals=0))
    ax.axhline(0.8, color=MUTED, linewidth=0.8, linestyle=":")
    ax.legend(loc="lower right")


def _draw_order_value_hist(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    ids = _periods(facts)
    labels = {ident: _label(facts, ident, locale) for ident in ids}
    rows = {ident: _series(facts, ident).get("order_value_hist") or [] for ident in ids}
    order = _union_order([[str(row.get("label")) for row in rows[ident]] for ident in ids])
    if not order:
        return
    values: dict[str, list[float]] = {}
    for ident in ids:
        lookup = {str(row.get("label")): float(row.get("share") or 0.0) for row in rows[ident]}
        values[ident] = [lookup.get(key, 0.0) for key in order]
    _grouped_bars(ax, order, values, labels, locale=locale)
    _axes(ax, "share of orders")
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0, decimals=0))


def _aft(facts: dict[str, Any], ident: str) -> dict[str, Any]:
    return (facts.get("aftersales") or {}).get(ident) or {}


def _draw_aft_lag(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    ids = _periods(facts)
    labels = {ident: _label(facts, ident, locale) for ident in ids}
    rows = {ident: _aft(facts, ident).get("lag_days") or [] for ident in ids}
    order = _union_order([[str(row.get("bin")) for row in rows[ident]] for ident in ids])
    if not order:
        return
    values: dict[str, list[float]] = {}
    for ident in ids:
        lookup = {str(row.get("bin")): float(row.get("share") or 0.0) for row in rows[ident]}
        values[ident] = [lookup.get(key, 0.0) for key in order]
    _grouped_bars(ax, order, values, labels, locale=locale)
    _axes(ax, "share of services")
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0, decimals=0))


def _draw_aft_reason(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    ids = _periods(facts)
    labels = {ident: _label(facts, ident, locale) for ident in ids}
    rows = {ident: _aft(facts, ident).get("reason_share") or [] for ident in ids}
    order = _union_order([[str(row.get("reason")) for row in rows[ident]] for ident in ids])[:8]
    if not order:
        return
    values: dict[str, list[float]] = {}
    for ident in ids:
        lookup = {str(row.get("reason")): float(row.get("share") or 0.0) for row in rows[ident]}
        values[ident] = [lookup.get(key, 0.0) for key in order]
    _grouped_bars(ax, order, values, labels, locale=locale, horizontal=True)
    _axes(ax, "share of services", grid_axis="x")
    ax.xaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0, decimals=0))


def _draw_aft_variant_rate(facts: dict[str, Any], ax: plt.Axes, locale: str) -> None:
    ids = _periods(facts)
    labels = {ident: _label(facts, ident, locale) for ident in ids}
    rows = {ident: _aft(facts, ident).get("variant_aft_rate") or [] for ident in ids}
    order = _union_order([[str(row.get("variant")) for row in rows[ident]] for ident in ids])
    if not order:
        return
    lookup = {
        ident: {str(row.get("variant")): float(row.get("as_rate") or 0.0) for row in rows[ident]} for ident in ids
    }
    order.sort(key=lambda key: -max(lookup[ident].get(key, 0.0) for ident in ids))
    values = {ident: [lookup[ident].get(key, 0.0) for key in order] for ident in ids}
    _grouped_bars(ax, order, values, labels, locale=locale)
    _axes(ax, "after-sales rate")
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0, decimals=0))


_DRAWERS: dict[str, Callable[[dict[str, Any], plt.Axes, str], None]] = {
    "daily_gmv": _draw_daily_gmv,
    "daily_orders": _draw_daily_orders,
    "daily_aov": _draw_daily_aov,
    "cumulative_gmv": _draw_cumulative_gmv,
    "segment_gmv": _draw_segment_gmv,
    "hourly_gmv": _draw_hourly_gmv,
    "weekday_gmv": _draw_weekday_gmv,
    "variant_share": _draw_variant_share,
    "brand_share": _draw_brand_share,
    "sku_pareto": _draw_sku_pareto,
    "price_band_share": _draw_price_band_share,
    "order_value_hist": _draw_order_value_hist,
    "aft_lag": _draw_aft_lag,
    "aft_reason": _draw_aft_reason,
    "aft_variant_rate": _draw_aft_variant_rate,
}


# pyplot keeps one global figure stack, and the UI renders charts on a worker
# thread while the process may be doing something else.  Serialise the whole
# pass rather than discover that pyplot is not thread-safe in production.
_CHART_LOCK = threading.Lock()


def render_charts(
    facts: dict[str, Any], out_dir: Path, *, locale: str = "zh-CN"
) -> list[dict[str, Any]]:
    """Write every chart into ``out_dir`` and describe them for the report."""
    with _CHART_LOCK:
        return _render_charts(facts, out_dir, locale=locale)


def _render_charts(
    facts: dict[str, Any], out_dir: Path, *, locale: str = "zh-CN"
) -> list[dict[str, Any]]:
    _configure()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[dict[str, Any]] = []
    for index, (chart_id, section, stem) in enumerate(CHART_SPECS, start=1):
        figure, ax = plt.subplots(figsize=FIGSIZE)
        try:
            _DRAWERS[chart_id](facts, ax, locale)
            figure.tight_layout()
            path = out_dir / f"{stem}.png"
            figure.savefig(path, dpi=DPI, facecolor="white", metadata={"Software": None})
        finally:
            plt.close(figure)
        written.append(
            {
                "n": index,
                "id": chart_id,
                "section": section,
                "file": f"charts/{stem}.png",
                "path": path,
            }
        )
    return written


__all__ = ["CHART_SPECS", "P1_COLOR", "P2_COLOR", "render_charts"]
