"""Value cleaning: strings in, typed values out, and a receipt for every change.

Four kinds of mess, each handled explicitly and counted:

* **money written with prose** -- ``412.00（系统计算中，该值仅供参考）``.  The
  parenthetical is stripped, the number is kept, and the cell is counted so the
  QA report can say how many rows were repaired.
* **statuses with a deletion marker** -- ``(删除)已完成``.  The marker is not
  cosmetic: those rows are excluded from GMV, so the prefix is peeled into its
  own boolean before anything aggregates.
* **empty** -- ``""``, ``-``, ``暂无``.  These become ``null``, never ``0``.  A
  missing price and a zero price are different facts.
* **line amounts** -- an order-level amount repeated on every line.  Allocating
  it down to lines is the only way to say which SKU earned what, so
  :func:`allocate_lines` does it once, here, and everything downstream uses
  ``line_gmv`` instead of re-deriving it.

Every counter in :class:`CleanStats` ends up in ``manifest.json`` or in a check;
none of this is silent.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from ..mapping.extract import SOURCE_FILE, SOURCE_ROW
from ..mapping.profile import Profile

MONEY_TOLERANCE = 0.01


@dataclass
class CleanStats:
    rows_in: int = 0
    rows_out: int = 0
    nulls: dict[str, int] = field(default_factory=dict)
    money_repaired: int = 0
    money_unparsed: int = 0
    thousand_separators: int = 0
    dates_unparsed: int = 0
    qty_unparsed: int = 0
    deleted_rows: int = 0
    deleted_zero_amount: int = 0
    blank_list_price_rows: int = 0
    unknown_status: int = 0
    empty_order_id: int = 0

    def count_null(self, name: str, count: int) -> None:
        if count:
            self.nulls[name] = count

    def as_dict(self) -> dict[str, Any]:
        return {
            "rows_in": self.rows_in,
            "rows_out": self.rows_out,
            "nulls": dict(sorted(self.nulls.items())),
            "money_repaired": self.money_repaired,
            "money_unparsed": self.money_unparsed,
            "thousand_separators": self.thousand_separators,
            "dates_unparsed": self.dates_unparsed,
            "qty_unparsed": self.qty_unparsed,
            "deleted_rows": self.deleted_rows,
            "deleted_zero_amount": self.deleted_zero_amount,
            "blank_list_price_rows": self.blank_list_price_rows,
            "unknown_status": self.unknown_status,
            "empty_order_id": self.empty_order_id,
        }


def _empty_tokens(profile: Profile) -> set[str]:
    tokens = profile.ingest.get("empty_tokens") or []
    return {str(token).strip().casefold() for token in tokens}


def as_text(value: Any, empties: set[str]) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        # Excel gave us a float for a 17-digit id; str() would add ".0"
        return str(int(value))
    if isinstance(value, bool):
        return "是" if value else "否"
    text = str(value).strip()
    if not text or text.casefold() in empties:
        return None
    return text


def as_money(
    value: Any,
    *,
    patterns: Sequence[re.Pattern[str]],
    separators: Sequence[str],
    empties: set[str],
    digits: int = 2,
    stats: CleanStats | None = None,
) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and value != value:  # NaN
            return None
        number = float(value)
        return round(number, digits) if stats is None else _rounded(number, digits)
    text = str(value).strip()
    if not text or text.casefold() in empties:
        return None
    repaired = False
    for pattern in patterns:
        text, hits = pattern.subn("", text)
        if hits:
            repaired = True
    stripped = text
    for separator in separators:
        if separator in stripped:
            if stats is not None:
                stats.thousand_separators += 1
            stripped = stripped.replace(separator, "")
    stripped = stripped.replace("¥", "").replace("￥", "").replace("元", "").strip()
    try:
        number = float(stripped)
    except (TypeError, ValueError):
        if stats is not None:
            stats.money_unparsed += 1
        return None
    if repaired and stats is not None:
        stats.money_repaired += 1
    return _rounded(number, digits)


def _rounded(number: float, digits: int) -> float:
    return round(number + 0.0, digits)  # +0.0 normalises -0.0


def as_int(value: Any, empties: set[str], stats: CleanStats | None = None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value:
            return None
        if value.is_integer():
            return int(value)
        if stats is not None:
            stats.qty_unparsed += 1
        return int(round(value))
    text = str(value).strip()
    if not text or text.casefold() in empties:
        return None
    try:
        number = float(text.replace(",", ""))
    except ValueError:
        if stats is not None:
            stats.qty_unparsed += 1
        return None
    if number.is_integer():
        return int(number)
    if stats is not None:
        stats.qty_unparsed += 1
    return int(round(number))


def as_datetime(
    value: Any, formats: Sequence[str], stats: CleanStats | None = None
) -> pd.Timestamp | None:
    if value is None:
        return None
    if isinstance(value, pd.Timestamp):
        return value
    if hasattr(value, "year") and hasattr(value, "month"):  # datetime / date
        return pd.Timestamp(value)
    # Excel serial date (1900 epoch, with the well-known 1900 leap-year bug).
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 20_000:
        return pd.Timestamp("1899-12-30") + pd.Timedelta(days=float(value))
    text = str(value).strip()
    if not text:
        return None
    for fmt in formats:
        try:
            return pd.Timestamp(pd.to_datetime(text, format=fmt))
        except (ValueError, TypeError):
            continue
    parsed = pd.to_datetime(text, errors="coerce")
    if parsed is not pd.NaT and not pd.isna(parsed):
        return pd.Timestamp(parsed)
    if stats is not None:
        stats.dates_unparsed += 1
    return None


def buyer_hash(account: str | None, salt: str = "jdreport") -> str | None:
    """Stable pseudonym. The account itself never leaves this function."""
    if not account:
        return None
    return hashlib.sha256(f"{salt}:{account}".encode()).hexdigest()[:16]


def _column(df: pd.DataFrame, name: str) -> pd.Series:
    if name in df.columns:
        return df[name]
    return pd.Series([None] * len(df), index=df.index, dtype=object)


# ---------------------------------------------------------------------------
# statuses
# ---------------------------------------------------------------------------
def split_deleted_prefix(status: str | None, prefixes: Sequence[str]) -> tuple[str | None, bool]:
    if status is None:
        return None, False
    text = status.lstrip()
    for prefix in prefixes:
        if text.startswith(prefix):
            return text[len(prefix) :].strip() or None, True
        # tolerate a space between the marker and the status word
        if text.startswith(prefix.strip()):
            return text[len(prefix.strip()) :].strip() or None, True
    return text, False


def canonical_status(
    status: str | None, vocab: Mapping[str, Any], unknown_label: str
) -> str:
    if status is None:
        return unknown_label
    matches: list[str] = []
    for bucket in ("cancelled", "completed", "in_flight"):
        values = vocab.get(bucket) or []
        if any(value and value in status for value in values):
            matches.append(bucket)
    if not matches:
        return unknown_label
    # "已取消" contains nothing from the other buckets, so ties are rare; prefer
    # the most specific bucket in declared order when one appears.
    return matches[0]


# ---------------------------------------------------------------------------
# sales
# ---------------------------------------------------------------------------
def clean_sales(df: pd.DataFrame, profile: Profile) -> tuple[pd.DataFrame, CleanStats]:
    stats = CleanStats(rows_in=len(df))
    empties = _empty_tokens(profile)
    date_formats = [str(f) for f in (profile.ingest.get("date_formats") or [])]
    cleaning = profile.cleaning
    patterns = [re.compile(p) for p in (cleaning.get("numeric_noise_patterns") or [])]
    separators = [str(s) for s in (cleaning.get("thousand_separators") or [])]
    digits = int(cleaning.get("round_money_to", 2))
    vocab = profile.section("status_vocab", default={}) or {}
    prefixes = [str(p) for p in (vocab.get("deleted_prefixes") or [])]
    unknown = str(cleaning.get("unknown_status_label") or "未知")

    out = pd.DataFrame(index=df.index)
    for column in (SOURCE_FILE, SOURCE_ROW):
        out[column] = df[column] if column in df.columns else None

    text_fields = ("order_id", "sku_id", "sku_name", "buyer_account", "source", "invoice_type")
    for name in text_fields:
        series = _column(df, name).map(lambda v: as_text(v, empties))
        stats.count_null(name, int(series.isna().sum()))
        out[name] = series

    for name in ("placed_at", "paid_at", "finished_at"):
        series = _column(df, name).map(lambda v: as_datetime(v, date_formats, stats))
        stats.count_null(name, int(series.isna().sum()))
        out[name] = series

    status_raw = _column(df, "status").map(lambda v: as_text(v, empties))
    split = status_raw.map(lambda v: split_deleted_prefix(v, prefixes))
    out["status_raw"] = status_raw
    out["is_deleted"] = split.map(lambda pair: pair[1])
    out["status_text"] = split.map(lambda pair: pair[0])
    out["status"] = out["status_text"].map(lambda v: canonical_status(v, vocab, unknown))
    stats.unknown_status = int((out["status"] == unknown).sum())
    stats.count_null("status", int(status_raw.isna().sum()))

    money_fields = ("list_price", "order_amount", "freight", "merchant_recv", "payable")
    for name in money_fields:
        series = _column(df, name).map(
            lambda v, n=name: as_money(
                v, patterns=patterns, separators=separators, empties=empties, digits=digits, stats=stats
            )
        )
        stats.count_null(name, int(series.isna().sum()))
        out[name] = series.astype("float64")
    stats.blank_list_price_rows = int(out["list_price"].isna().sum())

    qty = _column(df, "qty").map(lambda v: as_int(v, empties, stats))
    stats.count_null("qty", int(qty.isna().sum()))
    out["qty"] = qty.astype("Int64")

    out["date"] = out["placed_at"].dt.normalize()
    stats.count_null("date", int(out["date"].isna().sum()))
    out["hour"] = out["placed_at"].dt.hour.astype("Int64")
    out["weekday"] = out["placed_at"].dt.weekday.astype("Int64")

    out["buyer_hash"] = out["buyer_account"].map(buyer_hash)

    stats.deleted_rows = int(out["is_deleted"].sum())
    stats.deleted_zero_amount = int((out["is_deleted"] & (out["order_amount"].fillna(0) == 0)).sum())
    stats.empty_order_id = int(out["order_id"].isna().sum())
    stats.rows_out = len(out)
    return out, stats


# ---------------------------------------------------------------------------
# after-sales
# ---------------------------------------------------------------------------
def clean_aftersales(df: pd.DataFrame, profile: Profile) -> tuple[pd.DataFrame, CleanStats]:
    stats = CleanStats(rows_in=len(df))
    empties = _empty_tokens(profile)
    date_formats = [str(f) for f in (profile.ingest.get("date_formats") or [])]
    cleaning = profile.cleaning
    patterns = [re.compile(p) for p in (cleaning.get("numeric_noise_patterns") or [])]
    separators = [str(s) for s in (cleaning.get("thousand_separators") or [])]
    digits = int(cleaning.get("round_money_to", 2))

    out = pd.DataFrame(index=df.index)
    for column in (SOURCE_FILE, SOURCE_ROW):
        out[column] = df[column] if column in df.columns else None

    text_fields = (
        "service_id",
        "order_id",
        "as_status",
        "expectation",
        "reason_l1",
        "reason_l2",
        "return_method",
        "audit_result",
        "process_result",
        "auto_audit_type",
        "flash_refund",
        "outbound_status",
        "sku_id",
        "sku_name",
        "province",
        "city",
    )
    for name in text_fields:
        series = _column(df, name).map(lambda v: as_text(v, empties))
        stats.count_null(name, int(series.isna().sum()))
        out[name] = series

    for name in ("applied_at", "audited_at", "merchant_received_at", "picked_at"):
        series = _column(df, name).map(lambda v: as_datetime(v, date_formats, stats))
        stats.count_null(name, int(series.isna().sum()))
        out[name] = series

    for name in ("goods_amount", "refund_amount"):
        series = _column(df, name).map(
            lambda v, n=name: as_money(
                v, patterns=patterns, separators=separators, empties=empties, digits=digits, stats=stats
            )
        )
        stats.count_null(name, int(series.isna().sum()))
        out[name] = series.astype("float64")

    qty = _column(df, "qty").map(lambda v: as_int(v, empties, stats))
    out["qty"] = qty.astype("Int64")

    vocab = profile.section("aftersales_vocab", default={}) or {}
    physical = [str(v) for v in (vocab.get("physical_expectations") or [])]
    cancel_token = str(vocab.get("cancel_token") or "取消")
    flash_yes = {str(v).strip().casefold() for v in (vocab.get("flash_refund_yes") or [])}

    out["is_as_cancelled"] = out["as_status"].fillna("").str.contains(cancel_token, regex=False)
    out["is_physical"] = out["expectation"].fillna("").isin(physical)
    out["is_flash"] = out["flash_refund"].fillna("").str.strip().str.casefold().isin(flash_yes)
    out["is_auto_audit"] = out["auto_audit_type"].fillna("").str.contains("自动", regex=False)
    out["applied_date"] = out["applied_at"].dt.normalize()
    out["refund_amount"] = out["refund_amount"].fillna(0.0)
    stats.rows_out = len(out)
    return out, stats


# ---------------------------------------------------------------------------
# traffic
# ---------------------------------------------------------------------------
def clean_traffic(df: pd.DataFrame, profile: Profile) -> tuple[pd.DataFrame, CleanStats]:
    stats = CleanStats(rows_in=len(df))
    empties = _empty_tokens(profile)
    date_formats = [str(f) for f in (profile.ingest.get("date_formats") or [])]

    out = pd.DataFrame(index=df.index)
    for column in (SOURCE_FILE, SOURCE_ROW):
        out[column] = df[column] if column in df.columns else None
    out["date"] = _column(df, "date").map(lambda v: as_datetime(v, date_formats, stats))
    for name in ("visitors", "page_views", "cart_adds", "paying_buyers"):
        series = _column(df, name).map(lambda v: as_int(v, empties, stats))
        stats.count_null(name, int(series.isna().sum()))
        out[name] = series.astype("Int64")
    out["date"] = out["date"].dt.normalize()
    stats.rows_out = len(out)
    return out, stats


# ---------------------------------------------------------------------------
# order-level amounts and line allocation
# ---------------------------------------------------------------------------
def drop_deleted(df: pd.DataFrame) -> pd.DataFrame:
    if "is_deleted" not in df.columns:
        return df
    return df[~df["is_deleted"].astype(bool)].copy()


_ORDER_LEVEL_FIELDS = (
    "order_amount",
    "freight",
    "merchant_recv",
    "payable",
    "placed_at",
    "date",
    "status",
    "is_deleted",
)


def order_totals(df: pd.DataFrame) -> pd.DataFrame:
    """One row per order: the order-level amounts, taken once (trap 2)."""
    if df.empty:
        return pd.DataFrame(
            columns=["order_id", "order_amount", "freight", "merchant_recv", "payable",
                     "total_qty", "line_count", "n_list_price"]
        )
    grouped = df.groupby("order_id", sort=False)
    index = grouped.size().index
    # Only ``order_id``, ``qty``, ``order_amount`` and ``list_price`` are needed
    # to allocate a line; the other order-level fields are carried through when
    # the caller has them (the pipeline always does, a unit test may not).
    present = [name for name in _ORDER_LEVEL_FIELDS if name in df.columns]
    first = grouped[present].first() if present else pd.DataFrame(index=index)
    totals = pd.DataFrame(index=index)
    for name in _ORDER_LEVEL_FIELDS:
        totals[name] = first[name].reindex(index) if name in first.columns else pd.NA
    totals["total_qty"] = grouped["qty"].sum(min_count=0)
    totals["line_count"] = grouped.size()
    totals["n_list_price"] = grouped["list_price"].apply(lambda s: int(s.notna().sum()))
    return totals.reset_index()


def allocate_lines(df: pd.DataFrame, stats: CleanStats | None = None) -> pd.DataFrame:
    """Attach ``price_used``, ``line_weight`` and ``line_gmv`` to every line.

    ``line_gmv`` sums to the order amount by construction, so any metric that
    needs "which SKU earned the money" can group by SKU and stay consistent
    with the order-level GMV.
    """
    out = df.copy()
    if out.empty:
        for column in ("price_used", "line_weight", "line_gmv", "total_qty", "line_count"):
            out[column] = pd.Series(dtype="float64")
        return out

    totals = order_totals(out).set_index("order_id")
    out["total_qty"] = out["order_id"].map(totals["total_qty"]).astype("float64")
    out["line_count"] = out["order_id"].map(totals["line_count"]).astype("float64")
    order_amount = out["order_id"].map(totals["order_amount"]).astype("float64")
    out["order_amount"] = order_amount

    qty = out["qty"].astype("float64")
    # Implied unit price: what the customer paid per unit on average. Used only
    # when the list price cell is empty -- never to override a real price.
    implied = order_amount / out["total_qty"].where(out["total_qty"] > 0)
    out["price_used"] = out["list_price"].where(out["list_price"].notna(), implied)
    out["price_used"] = out["price_used"].fillna(0.0)

    gross = (out["price_used"] * qty).astype("float64")
    denom = gross.groupby(out["order_id"]).transform("sum")
    weight = (gross / denom.where(denom > 0)).fillna(0.0)
    # An order with no usable price at all falls back to quantity share, which
    # is exactly what "order_amount / total_qty * qty" means.
    no_price = weight.groupby(out["order_id"]).transform("sum") == 0
    qty_share = (qty / out["total_qty"].where(out["total_qty"] > 0)).fillna(0.0)
    weight = weight.where(~no_price, qty_share)
    out["line_weight"] = weight
    out["line_gmv"] = _allocate_exact(order_amount * weight, out["order_id"], order_amount)

    if stats is not None:
        stats.nulls.setdefault("line_gmv", 0)
    return out


def _allocate_exact(raw: pd.Series, order_ids: pd.Series, order_amount: pd.Series) -> pd.Series:
    """Round to cents, then push the rounding residual into the largest line.

    Without this, six price bands of 2-decimal numbers can add up to a cent or
    two away from the period GMV -- and an invariant that is "almost" true is
    worse than no invariant, because it teaches readers to ignore the check.
    """
    rounded = raw.round(2)
    residual = order_amount - rounded.groupby(order_ids).transform("sum")
    if not (residual.abs() > 0).any():
        return rounded
    # Give the whole residual to one line per order: the one with the largest
    # absolute amount, so the correction is as invisible as possible.
    index_of_max = (
        raw.abs().groupby(order_ids).idxmax().dropna().astype("int64")
    )
    adjusted = rounded.copy()
    for index in index_of_max:
        adjusted.loc[index] = round(float(adjusted.loc[index]) + float(residual.loc[index]), 2)
    return adjusted


def assert_line_allocation(df: pd.DataFrame, tolerance: float = MONEY_TOLERANCE) -> list[str]:
    """Invariant 5: line GMV inside an order adds up to the order amount."""
    if df.empty:
        return []
    sums = df.groupby("order_id")["line_gmv"].sum()
    amounts = df.groupby("order_id")["order_amount"].first()
    diff = (sums - amounts).abs()
    bad = diff[diff > tolerance]
    return [f"{order}: lines {sums[order]:.2f} vs order {amounts[order]:.2f}" for order in bad.index[:20]]


def null_report(df: pd.DataFrame, fields: Iterable[str], period: str) -> list[dict[str, Any]]:
    """``nulls[]`` entries for facts.json: one per field with missing values."""
    entries: list[dict[str, Any]] = []
    for name in fields:
        if name not in df.columns:
            entries.append({"path": f"metrics.{period}.{name}", "reason": "column absent"})
            continue
        missing = int(df[name].isna().sum())
        if missing:
            entries.append(
                {
                    "path": f"metrics.{period}.{name}",
                    "reason": f"{missing} of {len(df)} rows had no value",
                    "rows": missing,
                }
            )
    return entries


__all__ = [
    "MONEY_TOLERANCE",
    "CleanStats",
    "allocate_lines",
    "as_datetime",
    "as_int",
    "as_money",
    "as_text",
    "assert_line_allocation",
    "buyer_hash",
    "canonical_status",
    "clean_aftersales",
    "clean_sales",
    "clean_traffic",
    "drop_deleted",
    "null_report",
    "order_totals",
    "split_deleted_prefix",
]
