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
from .core import PeriodData, money, rate, ratio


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


_LEADING_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9&.+\-]*(?: [A-Za-z][A-Za-z0-9&.+\-]*){0,2}")


def _squash(text: str) -> str:
    return re.sub(r"[\s\u3000]+", "", text).casefold()


def _self_repeat(name: str, *, max_chars: int = 24, min_chars: int = 3) -> str | None:
    """The model a shop repeats at the end of its product titles.

    A JD title like ``Yswen适用Nebulanova16SE手机壳…自带镜头膜 Nebula nova 16 SE`` names the
    model twice; the tail is the readable one.  Picking the longest tail that also
    occurs earlier needs no model list and no network: it is the same "which part
    of this title is the product" question answered from the title itself.
    """
    text = re.sub(r"\s+", " ", name).strip()
    if len(text) <= min_chars * 2:
        return None
    limit = min(max_chars, len(text) - min_chars)
    for size in range(limit, min_chars - 1, -1):
        candidate = text[-size:].strip(" -_*/|、,，.。【】[]()（）")
        if len(candidate) < min_chars:
            continue
        if size < len(text):
            before = text[-size - 1]
            head = candidate[:1]
            if before.isascii() and before.isalnum() and head.isascii() and head.isalpha():
                continue  # sliced inside a latin word ("ro Max" out of "Pro Max")
        needle = _squash(candidate)
        if len(needle) < min_chars:
            continue
        if not any(ch.isdigit() for ch in candidate) and len(candidate) < 6:
            continue  # "Pro" matches inside "promax"; a model carries a number or a word
        words = [word.casefold() for word in candidate.split()]
        if all(word in _GENERIC_MODEL_WORDS for word in words):
            continue  # "Pro Max" repeats in a title, but it is a trim level, not a model
        if needle in _squash(text[: len(text) - size]):
            return candidate
    return None


def _variant_of(name: str | None, config: Mapping[str, Any]) -> str:
    fallback = str(config.get("fallback") or "未识别")
    if not name:
        return fallback
    extract = config.get("extract") or {}
    if extract.get("kind") == "regex":
        pattern = re.compile(str(extract.get("pattern")))
        match = pattern.search(name)
        if not match:
            return _variant_fallback(name, config, fallback)
        value = match.group(int(extract.get("group", 1)))
        value = _normalize_value(value, config.get("normalize") or [])
        aliases = config.get("aliases") or {}
        return str(aliases.get(value, value)) or fallback
    return fallback


_MAX_BRAND_CHARS = 20
_GENERIC_MODEL_WORDS = {
    "pro", "max", "plus", "ultra", "se", "mini", "air", "lite", "note", "ne", "gt",
    "青春版", "标准版", "版", "款",
}
_BRACKETED = re.compile(r"[\[【][^\]】]*[\]】]")
_TRAILING_SEPARATORS = " -_*/|、,，.。:："


def _tail_model(name: str, *, max_chars: int = 24) -> str | None:
    """The model written at the end of a title, when the title does not repeat it.

    ``…全包防摔 曜石黑 Aster X80ProMax`` ends with the thing being sold.  Taking the
    last tokens is only safe when they look like a model, so a phrase without any
    digit (``…男女ins简约设计``) is rejected rather than turned into a fake model.
    """
    text = _BRACKETED.sub(" ", name).replace("*", " ")
    tokens = [token.strip(_TRAILING_SEPARATORS) for token in re.split(r"\s+", text.strip())]
    tokens = [token for token in tokens if token]
    for count in (3, 2, 1):
        if len(tokens) < count:
            continue
        candidate = " ".join(tokens[-count:]).strip(_TRAILING_SEPARATORS)
        if not candidate or len(candidate) > max_chars:
            continue
        words = [word.casefold() for word in candidate.split()]
        if all(word in _GENERIC_MODEL_WORDS for word in words):
            continue  # "Pro Max" is a trim level, not a model
        if any(ch.isdigit() for ch in candidate):
            return candidate
    return None


def _variant_fallback(name: str, config: Mapping[str, Any], fallback: str) -> str:
    rules = config.get("fallback_extract") or {}
    if rules.get("kind") in {"self_repeat", "title_tail"}:
        value = _self_repeat(
            name,
            max_chars=int(rules.get("max_chars", 24)),
            min_chars=int(rules.get("min_chars", 3)),
        )
        if not value and rules.get("kind") == "title_tail":
            value = _tail_model(name, max_chars=int(rules.get("max_chars", 24)))
        if value:
            aliases = config.get("aliases") or {}
            return str(aliases.get(value, value))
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
        rules = config.get("fallback_extract") or {}
        if rules.get("kind") == "first_token":
            # 标题形如 "Yswen适用Nebula…" 时，品牌就是开头那段拉丁字母；先试它，
            # 再退到「第一个空格前的词」，最后才用整段标题（会被截断，宁可给其他）。
            match = _LEADING_NAME.match(name.strip())
            if match and len(match.group(0)) <= _MAX_BRAND_CHARS:
                return match.group(0).strip()
        token_index = int(extract.get("token", 0))
        parts = name.split()
        if token_index < len(parts):
            token = parts[token_index]
            # A brand is a latin word; a Chinese chunk here means the title has no
            # separate brand field, and the honest answer is the fallback.
            if len(token) <= _MAX_BRAND_CHARS and any(ch.isascii() and ch.isalpha() for ch in token):
                return token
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
                "gmv_share": rate(float(row["gmv"]) / total) if total else None,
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
        "top1pct_gmv": rate(concentration(series, 0.01) or 0.0),
        "top10pct_gmv": rate(concentration(series, 0.10) or 0.0),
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
        "new_sku_gmv_share": rate(float(new.sum()) / mine_total) if mine_total else None,
        "new_sku_reference": other_label,
        "churned_skus": [str(sku) for sku in churned.index],
        "churned_sku_gmv": money(float(churned.sum())),
        "churned_sku_share": rate(float(churned.sum()) / their_total) if their_total else None,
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
