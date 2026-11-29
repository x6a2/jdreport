"""Number, money and date formatting for the report.

The templates never format a number themselves.  Everything a reader sees is
formatted here, once, per locale, so that the same value cannot appear as
``12.3`` in a table and ``12.30`` in a sentence two paragraphs later.

Missing values are not ``None``/``NaN`` in the HTML: they render as an em dash.
HANDOFF §11 accepts a report only when it contains no ``None``/``NaN``, and a
reader is entitled to tell "zero" from "we do not know".
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

DASH = "—"

MONTHS_EN = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    return isinstance(value, float) and value != value


def _group(value: float, digits: int) -> str:
    return f"{value:,.{digits}f}"


class Fmt:
    """Locale-aware formatter.  One instance per rendered document."""

    def __init__(self, locale: str = "zh-CN") -> None:
        self.locale = locale
        self.zh = locale.lower().startswith("zh")

    # -- plain numbers ---------------------------------------------------
    def number(self, value: Any, digits: int = 0) -> str:
        if _is_missing(value):
            return DASH
        try:
            return _group(float(value), digits)
        except (TypeError, ValueError):
            return DASH

    def int(self, value: Any) -> str:
        return self.number(value, 0)

    def money(self, value: Any, digits: int = 2) -> str:
        if _is_missing(value):
            return DASH
        text = _group(float(value), digits)
        return f"{text} 元" if self.zh else f"¥{text}"

    def money_short(self, value: Any) -> str:
        """Card-sized money: ``1.5 万`` / ``15K``."""
        if _is_missing(value):
            return DASH
        amount = float(value)
        sign = "-" if amount < 0 else ""
        amount = abs(amount)
        if self.zh:
            if amount >= 1e8:
                return f"{sign}{amount / 1e8:.2f} 亿"
            if amount >= 1e4:
                return f"{sign}{amount / 1e4:.2f} 万"
            return f"{sign}{_group(amount, 0)}"
        for scale, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
            if amount >= scale:
                return f"{sign}¥{amount / scale:.2f}{suffix}"
        return f"{sign}¥{_group(amount, 0)}"

    def pct(self, value: Any, digits: int = 1, signed: bool = False) -> str:
        if _is_missing(value):
            return DASH
        amount = float(value) * 100
        text = f"{amount:.{digits}f}%"
        if signed and amount > 0:
            text = f"+{text}"
        return text

    def pp(self, value: Any, digits: int = 1) -> str:
        """Percentage points, for changes of a rate."""
        if _is_missing(value):
            return DASH
        amount = float(value) * 100
        text = f"{amount:+.{digits}f}pp" if not self.zh else f"{amount:+.{digits}f} 个百分点"
        return text

    def days(self, value: Any) -> str:
        if _is_missing(value):
            return DASH
        return f"{float(value):.1f} 天" if self.zh else f"{float(value):.1f} days"

    # -- dates -----------------------------------------------------------
    def date(self, value: Any) -> str:
        if _is_missing(value):
            return DASH
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value)
            except ValueError:
                return str(value)
        if isinstance(value, datetime):
            value = value.date()
        if not isinstance(value, date):
            return str(value)
        if self.zh:
            return value.strftime("%Y-%m-%d")
        return f"{MONTHS_EN[value.month - 1]} {value.day}, {value.year}"

    def range(self, start: Any, end: Any) -> str:
        if self.zh:
            return f"{self.date(start)} 至 {self.date(end)}"
        return f"{self.date(start)} – {self.date(end)}"

    # -- changes ---------------------------------------------------------
    def change(self, delta: Any) -> dict[str, str]:
        """``{"text": "+67.5%", "cls": "up"}`` for a change cell."""
        if not isinstance(delta, dict) or _is_missing(delta.get("pct")):
            return {"text": DASH, "cls": "flat"}
        pct = float(delta["pct"])
        cls = "up" if pct > 0 else ("down" if pct < 0 else "flat")
        arrow = "" if cls == "flat" else (" ▲" if cls == "up" else " ▼")
        return {"text": f"{self.pct(pct, 1, signed=True)}{arrow}", "cls": cls}

    def signed_money(self, value: Any) -> str:
        if _is_missing(value):
            return DASH
        amount = float(value)
        sign = "+" if amount > 0 else ""
        return f"{sign}{self.money(amount)}"

    def text(self, value: Any) -> str:
        if _is_missing(value):
            return DASH
        return str(value)


__all__ = ["DASH", "Fmt"]
