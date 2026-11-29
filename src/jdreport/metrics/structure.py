"""Structure: what the revenue is made of, and how concentrated it is.

Three questions, all answered on ``line_gmv`` so they add up to the order-level
GMV:

* **How many things are we selling?**  SKU count, model (variant) count.
* **How concentrated?**  The share earned by the top 1% and top 10% of SKUs --
  with ten SKUs those are one and one, which is the honest answer and a useful
  reminder that a concentration metric is only meaningful once the catalogue is
  big enough for it.
* **What changed between the periods?**  A new SKU that earns 6% of GMV and an
  old SKU that disappeared are the two facts a line-by-line comparison cannot
  show.

Dimension extraction lives here too, because "which model" and "which brand"
are properties of the SKU name, not of the order.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

import pandas as pd

from ..mapping.profile import Profile
from ..periods import PriceBands
from .core import PeriodData, money, ratio


# ---------------------------------------------------------------------------
# dimensions
# ---------------------------------------------------------------------------
def _normalize_value(value: str, rules: Sequence[str]) -> str:
    text = value
    for rule in rules:
        if rule == "strip":
            text = text.strip()
        elif rule == "collapse_ws":
            text = re.sub(r"\s+", " ", text).strip()
        elif rule == "upper":
            text = text.upper()
        elif rule == "lower":
            text = text.lower()
    return text


def _variant_of(name: str | None, config: Mapping[str, Any]) -> str:
    fallback = str(config.get("fallback") or "未识别")
    if not name:
        return fallback
    extract = config.get("extract") or {}
    if extract.get("kind") == "regex":
        pattern = re.compile(str(extract.get("pattern")))
        match = pattern.search(name)
        if not match:
            return fallback
        value = match.group(int(extract.get("group", 1)))
        value = _normalize_value(value, config.get("normalize") or [])
        aliases = config.get("aliases") or {}
        return str(aliases.get(value, value)) or fallback
    return fallback


def _brand_of(name: str | None, config: Mapping[str, Any]) -> str:
    fallback = str(config.get("fallback") or "其他")
    if not name:
        return fallback
    extract = config.get("extract") or {}
    if extract.get("kind") == "dictionary":
        for brand, tokens in (extract.get("entries") or {}).items():
            if any(str(token) in name for token in tokens):
                return str(brand)
        token_index = int(extract.get("token", 0))
        parts = name.split()
        if token_index < len(parts):
            return parts[token_index]
    return fallback


def apply_dimensions(
    lines: pd.DataFrame, profile: Profile, bands: PriceBands
) -> pd.DataFrame:
    out = lines.copy()
    variant_config = profile.section("dimensions", "variant", default={}) or {}
    brand_config = profile.section("dimensions", "brand", default={}) or {}
    out["variant"] = out["sku_name"].map(lambda name: _variant_of(name, variant_config))
    out["brand"] = out["sku_name"].map(lambda name: _brand_of(name, brand_config))
    labels = {band.id: band.label for band in [*bands.bands, bands.unknown]}
    out["price_band"] = out["price_used"].map(lambda value: bands.assign(value).id)
    out["price_band_label"] = out["price_band"].map(labels)
    return out


def dimension_table(
    lines: pd.DataFrame, column: str, label_column: str | None = None
) -> list[dict[str, Any]]:
    if lines.empty or column not in lines.columns:
        return []
    grouped = lines.groupby(column).agg(
        gmv=("line_gmv", "sum"),
        units=("qty", "sum"),
        skus=("sku_id", "nunique"),
        orders=("order_id", "nunique"),
    )
    total = float(grouped["gmv"].sum()) or 0.0
    rows: list[dict[str, Any]] = []
    for key, row in grouped.sort_values("gmv", ascending=False).iterrows():
        label = key
        if label_column and label_column in lines.columns:
            labels = lines.loc[lines[column] == key, label_column].dropna()
            if len(labels):
                label = labels.iloc[0]
        rows.append(
            {
                "key": str(key),
                "label": str(label),
                "gmv": money(float(row["gmv"])),
                "gmv_share": round(float(row["gmv"]) / total, 6) if total else None,
                "units": int(row["units"]),
                "skus": int(row["skus"]),
                "orders": int(row["orders"]),
                "aov": money(ratio(float(row["gmv"]), int(row["orders"]))),
            }
        )
    return rows


# ---------------------------------------------------------------------------
# SKU structure
# ---------------------------------------------------------------------------
def sku_gmv(data: PeriodData) -> pd.Series:
    if data.lines.empty:
        return pd.Series(dtype="float64")
    return data.lines.groupby("sku_id")["line_gmv"].sum().sort_values(ascending=False)


def _top_share(series: pd.Series, count: int) -> float | None:
    total = float(series.sum())
    if not total:
        return None
    return float(series.head(count).sum()) / total


def concentration(series: pd.Series, fraction: float) -> float | None:
    if series.empty:
        return None
    count = max(1, int(-(-len(series) * fraction // 1)))  # ceil
    return _top_share(series, count)


def structure_metrics(data: PeriodData, bands: PriceBands) -> dict[str, Any]:
    lines = data.lines
    if lines.empty:
        return {
            "sku_count": 0,
            "variant_count": 0,
            "top1pct_gmv": None,
            "top10pct_gmv": None,
            "top10_sku_gmv": None,
            "sku_gmv_concentration": None,
        }
    series = sku_gmv(data)
    return {
        "sku_count": int(lines["sku_id"].nunique()),
        "variant_count": int(lines["variant"].nunique()) if "variant" in lines else 0,
        "top1pct_gmv": round(concentration(series, 0.01) or 0.0, 6),
        "top10pct_gmv": round(concentration(series, 0.10) or 0.0, 6),
        "top10_sku_gmv": money(float(series.head(10).sum())),
        "top1pct_sku_count": max(1, int(-(-len(series) * 0.01 // 1))),
        "sku_gmv_concentration": "share of GMV earned by the top 1% of SKUs",
    }


def cross_period_sku(data: PeriodData, other: PeriodData, other_label: str) -> dict[str, Any]:
    """New and churned SKUs, expressed as a share of GMV."""
    mine = sku_gmv(data)
    theirs = sku_gmv(other)
    if mine.empty or theirs.empty:
        return {"new_sku_gmv_share": None, "churned_sku_share": None}
    new = mine[[sku not in set(theirs.index) for sku in mine.index]]
    churned = theirs[[sku not in set(mine.index) for sku in theirs.index]]
    mine_total = float(mine.sum()) or 0.0
    their_total = float(theirs.sum()) or 0.0
    return {
        "new_skus": [str(sku) for sku in new.index],
        "new_sku_gmv": money(float(new.sum())),
        "new_sku_gmv_share": round(float(new.sum()) / mine_total, 6) if mine_total else None,
        "new_sku_reference": other_label,
        "churned_skus": [str(sku) for sku in churned.index],
        "churned_sku_gmv": money(float(churned.sum())),
        "churned_sku_share": round(float(churned.sum()) / their_total, 6) if their_total else None,
        "churned_sku_reference": other_label,
    }


def sku_table(lines: pd.DataFrame) -> list[dict[str, Any]]:
    """Per-SKU rows, for the appendix and the concentration curve.

    ``variant``/``brand`` are carried along so the appendix can answer "which
    model does this SKU fit" without a second join -- the report may not join.
    """
    rows = dimension_table(lines, "sku_id", "sku_name")
    if not rows or "variant" not in lines.columns:
        return rows
    first = lines.drop_duplicates("sku_id").set_index("sku_id")
    for row in rows:
        if row["key"] in first.index:
            variant = first.at[row["key"], "variant"]
            brand = first.at[row["key"], "brand"] if "brand" in first.columns else None
            row["variant"] = None if variant is None else str(variant)
            row["brand"] = None if brand is None else str(brand)
    return rows


__all__ = [
    "apply_dimensions",
    "concentration",
    "cross_period_sku",
    "dimension_table",
    "sku_gmv",
    "sku_table",
    "structure_metrics",
]
