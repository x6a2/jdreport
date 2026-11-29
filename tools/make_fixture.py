#!/usr/bin/env python
"""Generate the synthetic fixture universe used by every test in this repo.

Why this file exists
--------------------
HANDOFF §10.1 requires the eight data traps to be *designed first* and then filled
with data ("先造 8 个坑，再补数据"), the result to be reproducible from a fixed seed,
under 2 MB, and committed. This script is the single source of that universe, so the
fixture cannot drift away from the documentation in ``docs/TRAPS.md``.

The universe: two fictional brands (Lumen, Halcyon) selling water-filter cartridges
for three appliance variants (A1, A2 Pro, X9). ~650 orders in P1, ~950 in P2, plus
after-sales and traffic files. Nothing is sampled from real data — names, addresses
and phone numbers are obviously fake, and the only realistic thing is the *shape* of
the traps.

Determinism
-----------
* one seeded ``random.Random`` for the whole run; no wall clock, no ``uuid4``;
* xlsx zip entries are rewritten with fixed timestamps and fixed docProps dates;
* encryption salts come from a seeded RNG and the CFB directory FILETIME is fixed
  (DECISIONS D-11), so the encrypted fixture is byte-stable as well.

Usage
-----
    python tools/make_fixture.py                 # (re)generate tests/fixtures
    python tools/make_fixture.py --out /tmp/fx   # generate elsewhere
    python tools/make_fixture.py --verify-only   # re-check existing files, no writes
    python tools/make_fixture.py --check-determinism   # build twice, compare hashes
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import random
import re
import shutil
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = REPO_ROOT / "tests" / "fixtures"
PROFILE_PATH = REPO_ROOT / "src" / "jdreport" / "platforms" / "jd.yaml"

SEED = 20261129

# The one password used by the encrypted fixture. Test-only: it must never be written
# into a fixture, the manifest or a log (DECISIONS D-12).
PASSWORD = "fixture-pass-2026"

# Fixed timestamp for every generated document property and zip entry.
FIXED_TS = datetime(2026, 11, 30, 0, 0, 0)
FIXED_FILETIME = 133_000_000_000_000_000  # arbitrary but constant (2022-ish)

SALES_COLUMNS = [
    "订单号", "下单时间", "付款确认时间", "订单完成时间", "订单状态", "订单来源",
    "发票类型", "商品ID", "商品名称", "京东价", "订购数量", "订单金额", "运费金额",
    "商家应收", "应付金额", "下单帐号", "客户姓名", "客户地址", "联系电话",
    "虚拟号过期时间",
]

AFTERSALES_COLUMNS = [
    "服务单号", "订单号", "售后申请时间", "审核时间", "商家收货时间", "取件时间",
    "售后状态", "客户期望", "一级申请原因", "二级申请原因", "返回方式", "审核结果",
    "处理结果", "自动审核类型", "是否闪退订单", "出库状态", "商品编号", "商品名称",
    "商品数量", "商品金额", "退款金额", "省", "市",
]

TRAFFIC_COLUMNS = ["日期", "访客数", "浏览量", "加购件数", "支付买家数"]

MONEY_COLUMNS = {
    "京东价", "订单金额", "运费金额", "商家应收", "应付金额",
    "商品金额", "退款金额",
}
INT_COLUMNS = {"订购数量", "商品数量", "访客数", "浏览量", "加购件数", "支付买家数"}
TEXT_COLUMNS = {"订单号", "服务单号", "商品ID", "商品编号", "下单帐号", "虚拟号过期时间"}

# Brand tokens that must never appear in the fixture (HANDOFF §12.5).
REAL_BRAND_DENYLIST = [
    "小米", "华为", "美的", "海尔", "沁园", "安吉尔", "飞利浦", "史密斯", "格力",
    "3M", "AO史密斯", "怡口", "碧然德", "京东自营",
]


# ---------------------------------------------------------------------------
# Calendar constants (mirror src/jdreport/platforms/jd.yaml; the profile check below
# fails loudly if the two ever disagree)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Phase:
    id: str
    start: date
    end: date
    multiplier: float


PROMO_PHASES = [
    Phase("warmup", date(2026, 10, 24), date(2026, 10, 31), 1.50),
    Phase("peak", date(2026, 11, 1), date(2026, 11, 10), 2.00),
    Phase("bigday", date(2026, 11, 11), date(2026, 11, 11), 3.20),
    Phase("encore", date(2026, 11, 12), date(2026, 11, 13), 1.40),
]
HOLIDAY_START = date(2026, 10, 1)
HOLIDAY_END = date(2026, 10, 7)

OVERLAP_DAY = date(2026, 10, 24)


@dataclass(frozen=True)
class Period:
    id: str
    label: str
    start: date
    end: date
    base_orders_per_day: float
    promo: bool
    as_rate: float
    as_cutoff: datetime


P1 = Period(
    id="P1",
    label="对比期",
    start=date(2026, 9, 24),
    end=date(2026, 10, 23),
    base_orders_per_day=23.5,
    promo=False,
    as_rate=0.11,
    as_cutoff=datetime(2026, 10, 24, 15, 50),
)
P2 = Period(
    id="P2",
    label="本期",
    start=date(2026, 10, 24),
    end=date(2026, 11, 23),
    base_orders_per_day=24.0,
    promo=True,
    as_rate=0.11,
    as_cutoff=datetime(2026, 11, 13, 15, 50),
)
PERIODS = [P1, P2]

# Trap parameters (documented in docs/TRAPS.md).
MULTI_SKU_RATE = 0.012
MULTI_SKU_FLOOR = 6
DELETED_RATE = 0.10
DELETED_ZERO_SHARE = 0.50
TEXT_AMOUNT_RATE = 0.01
BLANK_PRICE_ORDERS = ("P2",)
TEXT_AMOUNT_SUFFIX = "（系统计算中，该值仅供参考）"
# OLE2 compound-file signature; every ECMA-376 encrypted .xlsx starts with it.
ENCRYPTED_MAGIC = "d0cf11e0"

_HOURS_BASE = [7, 5, 3, 2, 1, 1, 2, 3, 4, 6, 8, 7, 5, 6, 6, 5, 5, 5, 6, 7, 9, 10, 9, 7]
_WEEKDAY_FACTOR = [0.95, 0.92, 0.96, 1.00, 1.08, 1.22, 1.10]  # Mon..Sun

_SOURCES = [("移动端订单", 0.68), ("PC端订单", 0.24), ("暂无来源", 0.08)]
_INVOICE = [("电子发票", 0.86), ("不需发票", 0.12), ("纸质发票", 0.02)]


class FixtureError(RuntimeError):
    """A generated fixture does not contain what it claims to contain."""


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Sku:
    sku_id: str
    brand: str
    variant: str
    edition: str
    list_price: float
    weights: dict[str, float]  # period id -> relative sales weight

    @property
    def name(self) -> str:
        return f"{self.brand} 净水器滤芯 适配 {self.variant} 型 {self.edition}"


def build_catalog() -> list[Sku]:
    return [
        Sku("SKU-LM-A1-STD", "Lumen", "A1", "标准版", 99.0, {"P1": 26, "P2": 20}),
        Sku("SKU-LM-A2P-STD", "Lumen", "A2 Pro", "标准版", 159.0, {"P1": 20, "P2": 24}),
        Sku("SKU-LM-A2P-PRO", "Lumen", "A2 Pro", "增强版", 219.0, {"P1": 12, "P2": 17}),
        # new in P2 (drives new_sku_gmv_share)
        Sku("SKU-LM-A2P-MINI", "Lumen", "A2 Pro", "迷你版", 129.0, {"P2": 9}),
        Sku("SKU-LM-X9-STD", "Lumen", "X9", "标准版", 289.0, {"P1": 12, "P2": 13}),
        Sku("SKU-LM-X9-PRO", "Lumen", "X9", "增强版", 349.0, {"P1": 5, "P2": 6}),
        # discontinued in P2 (drives churned_sku_share)
        Sku("SKU-LM-X9-CLASSIC", "Lumen", "X9", "经典版", 259.0, {"P1": 4}),
        Sku("SKU-HL-A1-GEN", "Halcyon", "A1", "通用版", 79.0, {"P1": 9, "P2": 6}),
        Sku("SKU-HL-A2P-GEN", "Halcyon", "A2 Pro", "通用版", 129.0, {"P1": 8, "P2": 6}),
        Sku("SKU-HL-X9-GEN", "Halcyon", "X9", "通用版", 239.0, {"P1": 4, "P2": 4}),
    ]


# ---------------------------------------------------------------------------
# Small deterministic helpers
# ---------------------------------------------------------------------------
def _poisson(rng: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    if lam > 30:  # normal approximation keeps the loop cheap for big days
        return max(0, int(round(rng.gauss(lam, math.sqrt(lam)))))
    limit = math.exp(-lam)
    k, p = 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def _weighted(rng: random.Random, pairs: list[tuple[str, float]]) -> str:
    total = sum(w for _, w in pairs)
    r = rng.random() * total
    acc = 0.0
    for key, weight in pairs:
        acc += weight
        if r <= acc:
            return key
    return pairs[-1][0]


def _weighted_index(rng: random.Random, weights: list[float]) -> int:
    total = sum(weights)
    r = rng.random() * total
    acc = 0.0
    for i, weight in enumerate(weights):
        acc += weight
        if r <= acc:
            return i
    return len(weights) - 1


def _hour_weights(promo: bool, bigday: bool) -> list[float]:
    weights = [float(v) for v in _HOURS_BASE]
    if promo:
        for hour, mult in ((0, 3.0), (1, 2.4), (20, 1.6), (21, 1.8), (22, 1.7)):
            weights[hour] *= mult
    if bigday:
        for hour, mult in ((0, 4.0), (1, 3.0), (2, 2.0), (20, 2.0), (21, 2.0), (22, 2.5)):
            weights[hour] *= mult
    return weights


def _day_multiplier(day: date, period: Period) -> float:
    mult = 1.0
    if period.promo:
        for phase in PROMO_PHASES:
            if phase.start <= day <= phase.end:
                mult *= phase.multiplier
                break
    if HOLIDAY_START <= day <= HOLIDAY_END:
        mult *= 0.80  # couriers slow down, but orders do not stop
    return mult


def _days(period: Period) -> list[date]:
    n = (period.end - period.start).days + 1
    return [period.start + timedelta(days=i) for i in range(n)]


def _dt(day: date, hour: int, minute: int, second: int) -> datetime:
    return datetime.combine(day, time(hour, minute, second))


class _Namer:
    """Monotonic id source. Never random: ids must be stable across runs."""

    def __init__(self) -> None:
        self._buyers = 0

    def buyer(self) -> str:
        self._buyers += 1
        return f"jd_acc_{self._buyers:05d}"


# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------
@dataclass
class Line:
    sku: Sku
    qty: int
    list_price: float | None


@dataclass
class Order:
    order_id: str
    placed_at: datetime
    buyer: str
    lines: list[Line]
    amount: float
    freight: float
    recv: float
    payable: float
    status: str
    source: str
    invoice: str
    deleted: bool = False
    zero_amount: bool = False
    amount_as_text: bool = False

    @property
    def n_lines(self) -> int:
        return len(self.lines)


def _assign_buyers(
    rng: random.Random,
    n_orders: int,
    *,
    earlier: list[str] | None,
    p_earlier: float,
    p_repeat: float,
    namer: _Namer,
) -> list[str]:
    """Chronological buyer assignment.

    Repeat purchases are what make ``repeat_rate`` and the cohort metrics meaningful;
    without them every buyer has exactly one order and those numbers are trivial.
    """
    seen: list[str] = []
    out: list[str] = []
    for _ in range(n_orders):
        r = rng.random()
        if earlier and r < p_earlier:
            out.append(rng.choice(earlier))
        elif seen and r < p_earlier + p_repeat:
            out.append(rng.choice(seen))
        else:
            buyer = namer.buyer()
            seen.append(buyer)
            out.append(buyer)
    return out


def _pick_sku(rng: random.Random, catalog: list[Sku], period_id: str) -> Sku:
    options = [(sku.sku_id, sku.weights.get(period_id, 0.0)) for sku in catalog]
    options = [(sid, w) for sid, w in options if w > 0]
    sku_id = _weighted(rng, options)
    return next(s for s in catalog if s.sku_id == sku_id)


def _multi_line_orders(rng: random.Random, total: int, catalog: list[Sku], period_id: str) -> dict[int, int]:
    """Pick order indexes that carry 2–3 lines, plus the line pattern for each.

    Pattern ids: 0 = three lines, 1 = same SKU twice with different quantities,
    2 = one expensive + one cheap line, 3 = random pair.
    """
    n_multi = max(MULTI_SKU_FLOOR, round(MULTI_SKU_RATE * total))
    n_multi = min(n_multi, max(1, total // 5))
    chosen: dict[int, int] = {}
    if n_multi <= 0:
        return chosen
    step = max(6, total // n_multi)
    idx = int(step * 0.55) or 3
    rank = 0
    while len(chosen) < n_multi and idx < total:
        chosen[idx] = min(rank, 3)  # 0/1/2 are the guaranteed edge cases, 3 = random pair
        rank += 1
        idx += step
    return chosen


def _gen_orders(
    rng: random.Random,
    period: Period,
    catalog: list[Sku],
    namer: _Namer,
    *,
    earlier_buyers: list[str] | None,
    id_prefix: str,
    seq_start: int,
) -> list[Order]:
    days = _days(period)
    counts: list[tuple[date, int]] = []
    for day in days:
        lam = (
            period.base_orders_per_day
            * _WEEKDAY_FACTOR[day.weekday()]
            * _day_multiplier(day, period)
            * rng.uniform(0.86, 1.14)
        )
        counts.append((day, _poisson(rng, lam)))

    total = sum(n for _, n in counts)
    buyers = _assign_buyers(
        rng,
        total,
        earlier=earlier_buyers,
        p_earlier=0.35 if earlier_buyers else 0.0,
        p_repeat=0.25 if earlier_buyers else 0.20,
        namer=namer,
    )

    multi = _multi_line_orders(rng, total, catalog, period.id)

    orders: list[Order] = []
    cursor = 0
    seq = seq_start
    for day, n in counts:
        promo = period.promo and any(p.start <= day <= p.end for p in PROMO_PHASES)
        bigday = period.promo and day == date(2026, 11, 11)
        hour_w = _hour_weights(promo, bigday)
        for _ in range(n):
            idx = cursor
            cursor += 1
            seq += 1
            hour = _weighted_index(rng, hour_w)
            placed = _dt(day, hour, rng.randrange(60), rng.randrange(60))
            order_id = f"{id_prefix}{seq:015d}"

            if idx in multi:
                pattern = multi[idx]
                lines = _build_multi_lines(rng, catalog, period.id, pattern)
            else:
                sku = _pick_sku(rng, catalog, period.id)
                qty = 1 if rng.random() < 0.72 else (2 if rng.random() < 0.82 else 3)
                lines = [Line(sku=sku, qty=qty, list_price=sku.list_price)]

            gross = sum((line.list_price or 0.0) * line.qty for line in lines)
            disc = _discount(rng, promo)
            amount = round(gross * disc, 2)
            freight = 6.0 if (gross < 110 and rng.random() < 0.5) else 0.0
            recv = round(amount * 0.945, 2)
            payable = round(amount + freight, 2)

            status = _status_for(rng, placed, period)
            orders.append(
                Order(
                    order_id=order_id,
                    placed_at=placed,
                    buyer=buyers[idx],
                    lines=lines,
                    amount=amount,
                    freight=freight,
                    recv=recv,
                    payable=payable,
                    status=status,
                    source=_weighted(rng, _SOURCES),
                    invoice=_weighted(rng, _INVOICE),
                )
            )

    _apply_traps(rng, orders, period)
    return orders


def _build_multi_lines(
    rng: random.Random, catalog: list[Sku], period_id: str, pattern: int
) -> list[Line]:
    if pattern == 0:  # three lines
        picks = _distinct(rng, catalog, period_id, 3)
        return [Line(s, 1, s.list_price) for s in picks]
    if pattern == 1:  # same SKU, different quantities (equal unit price)
        sku = _pick_sku(rng, catalog, period_id)
        return [Line(sku, 2, sku.list_price), Line(sku, 3, sku.list_price)]
    if pattern == 2:  # expensive + cheap
        priced = sorted(catalog, key=lambda s: s.list_price)
        cheap = priced[0]
        expensive = priced[-1]
        return [Line(expensive, 1, expensive.list_price), Line(cheap, 1, cheap.list_price)]
    picks = _distinct(rng, catalog, period_id, 2)
    return [Line(s, 1 if rng.random() < 0.8 else 2, s.list_price) for s in picks]


def _distinct(rng: random.Random, catalog: list[Sku], period_id: str, n: int) -> list[Sku]:
    pool = [s for s in catalog if s.weights.get(period_id, 0.0) > 0]
    picked = rng.sample(pool, min(n, len(pool)))
    while len(picked) < n:
        picked.append(pool[len(picked) % len(pool)])
    return picked


_DISCOUNTS_BASELINE = [
    ("1.00", 0.18), ("0.98", 0.12), ("0.95", 0.25), ("0.90", 0.25),
    ("0.85", 0.12), ("0.80", 0.08),
]
_DISCOUNTS_PROMO = [
    ("0.95", 0.10), ("0.90", 0.18), ("0.85", 0.26), ("0.80", 0.24),
    ("0.75", 0.14), ("0.70", 0.08),
]


def _discount(rng: random.Random, promo: bool) -> float:
    pairs = _DISCOUNTS_PROMO if promo else _DISCOUNTS_BASELINE
    return float(_weighted(rng, pairs))


def _status_for(rng: random.Random, placed: datetime, period: Period) -> str:
    ref = datetime.combine(period.end, time(23, 59, 59))
    age_hours = (ref - placed).total_seconds() / 3600.0
    if age_hours < 24:
        pairs = [("等待出库", 0.70), ("待收货", 0.22), ("已取消", 0.08)]
    elif age_hours < 72:
        pairs = [("待收货", 0.55), ("完成", 0.30), ("等待出库", 0.05), ("已取消", 0.10)]
    else:
        pairs = [("完成", 0.955), ("已取消", 0.040), ("待收货", 0.005)]
    return _weighted(rng, pairs)


def _apply_traps(rng: random.Random, orders: list[Order], period: Period) -> None:
    """Apply the row-level traps *after* the story is generated.

    Order matters: the design (amounts, line counts) comes first, then the noise that
    real exports carry. Doing it the other way round would let a trap change the story.
    """
    # trap 4: deleted status prefix, half of them with a zeroed amount
    for order in orders:
        if rng.random() < DELETED_RATE:
            order.deleted = True
            if rng.random() < DELETED_ZERO_SHARE:
                order.zero_amount = True
                order.amount = 0.0
                order.recv = 0.0
                order.payable = 0.0
                order.freight = 0.0

    # trap 3: numeric value carrying a bracketed note
    n_text = max(1, round(TEXT_AMOUNT_RATE * len(orders)))
    candidates = [o for o in orders if not o.deleted and not o.zero_amount]
    for order in rng.sample(candidates, min(n_text, len(candidates))):
        order.amount_as_text = True

    # extra edge case: blank list price on a couple of orders (D-19)
    if period.id in BLANK_PRICE_ORDERS:
        singles = [o for o in orders if o.n_lines == 1 and not o.deleted][:3]
        multiples = [o for o in orders if o.n_lines == 2 and not o.deleted][:1]
        for order in singles:
            order.lines[0].list_price = None
        for order in multiples:
            order.lines[-1].list_price = None


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------
_PII_PHONE_PREFIX = "1380013"


def _paid_at(order: Order) -> datetime:
    # Deterministic: int(order_id[-6:]) instead of hash(), which is salted per process.
    return order.placed_at + timedelta(minutes=1 + int(order.order_id[-6:]) % 19)


def _finished_at(order: Order) -> datetime | None:
    if order.status != "完成":
        return None
    return order.placed_at + timedelta(days=2, hours=3, minutes=11)


def _virtual_expiry(order: Order) -> datetime:
    return order.placed_at + timedelta(days=7)


def _fmt(dt: datetime | None) -> str:
    return "" if dt is None else dt.strftime("%Y-%m-%d %H:%M:%S")


def sales_rows(orders: list[Order]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for order in orders:
        status = ("(删除)" if order.deleted else "") + order.status
        tail = int(order.order_id[-6:])
        pii_name = f"虚构用户{tail % 997:03d}"
        pii_addr = f"示例省示例市演示路{tail % 500}号"
        pii_phone = f"{_PII_PHONE_PREFIX}{tail % 10000:04d}"
        for line in order.lines:
            if order.amount_as_text:
                amount_cell: Any = f"{order.amount:.2f}{TEXT_AMOUNT_SUFFIX}"
            else:
                amount_cell = order.amount
            rows.append(
                [
                    order.order_id,
                    _fmt(order.placed_at),
                    _fmt(_paid_at(order)),
                    _fmt(_finished_at(order)),
                    status,
                    order.source,
                    order.invoice,
                    line.sku.sku_id,
                    line.sku.name,
                    None if line.list_price is None else round(line.list_price, 2),
                    line.qty,
                    amount_cell,
                    round(order.freight, 2),
                    round(order.recv, 2),
                    round(order.payable, 2),
                    order.buyer,
                    pii_name,
                    pii_addr,
                    pii_phone,
                    _fmt(_virtual_expiry(order)),
                ]
            )
    rows.sort(key=lambda r: r[1])  # chronological, like a real export
    return rows


# ---------------------------------------------------------------------------
# After-sales
# ---------------------------------------------------------------------------
@dataclass
class Service:
    service_id: str
    order: Order
    line_index: int
    applied_at: datetime
    status: str
    expectation: str
    reason_l1: str
    reason_l2: str
    return_method: str
    audit_result: str
    process_result: str
    auto_audit: str
    flash_refund: str
    outbound: str
    qty: int
    goods_amount: float
    refund_amount: float
    province: str
    city: str


_EXPECTATIONS = [("退货", 0.45), ("仅退款", 0.30), ("换货", 0.15), ("维修", 0.06), ("补发", 0.04)]

_REASONS_L1 = [
    ("商品质量问题", 0.30),
    ("7天无理由退货", 0.22),
    ("尺寸/型号不匹配", 0.18),
    ("包装破损", 0.10),
    ("发错货", 0.06),
    ("少件/漏发", 0.05),
    ("价格问题", 0.04),
    ("其他", 0.05),
]
_REASONS_L2 = {
    "商品质量问题": [("漏水", 0.35), ("异味", 0.25), ("过滤效果差", 0.25), ("外观划痕", 0.15)],
    "7天无理由退货": [("不想要了", 0.60), ("买错型号", 0.40)],
    "尺寸/型号不匹配": [("装不上", 0.70), ("尺寸偏大", 0.30)],
    "包装破损": [("外箱破损", 0.55), ("内包装破损", 0.45)],
    "发错货": [("发错型号", 0.60), ("发错数量", 0.40)],
    "少件/漏发": [("少发滤芯", 0.70), ("漏发赠品", 0.30)],
    "价格问题": [("降价了", 0.60), ("优惠未生效", 0.40)],
    "其他": [("客户未说明", 0.70), ("重复提交", 0.30)],
}

_AS_STATUS = [("完成", 0.55), ("处理中", 0.20), ("取消", 0.12), ("已关闭", 0.08), ("待审核", 0.05)]
_AUDIT_RESULT = [("通过", 0.78), ("驳回", 0.12), ("待审核", 0.10)]
_AUTO_AUDIT = [("自动审核", 0.35), ("", 0.65)]
_FLASH = [("是", 0.28), ("否", 0.72)]
_OUTBOUND = [("已签收", 0.60), ("已出库", 0.20), ("未出库", 0.20)]
_RETURN_METHOD = [("上门取件", 0.55), ("客户寄回", 0.25), ("无需返回", 0.20)]
_PLACES = [("示例省", "示例市"), ("示例省", "演示市"), ("测试省", "样例市")]

_LAG_BINS = [(0.02, 1.0, 0.30), (1.0, 3.0, 0.32), (3.0, 7.0, 0.20),
             (7.0, 15.0, 0.10), (15.0, 30.0, 0.05), (30.0, 60.0, 0.03)]

_PROCESS_RESULT = {
    "退货": [("退款成功", 0.86), ("等待收货", 0.10), ("已关闭", 0.04)],
    "仅退款": [("退款成功", 0.90), ("已关闭", 0.10)],
    "换货": [("换货发出", 0.84), ("等待收货", 0.12), ("已关闭", 0.04)],
    "维修": [("维修完成", 0.80), ("维修中", 0.14), ("已关闭", 0.06)],
    "补发": [("补发完成", 0.85), ("待补发", 0.12), ("已关闭", 0.03)],
}


def _sample_lag(rng: random.Random) -> timedelta:
    bins = [(a, b, w) for a, b, w in _LAG_BINS]
    total = sum(w for _, _, w in bins)
    r = rng.random() * total
    acc = 0.0
    for low, high, weight in bins:
        acc += weight
        if r <= acc:
            return timedelta(days=rng.uniform(low, high))
    low, high, _ = bins[-1]
    return timedelta(days=rng.uniform(low, high))


def line_weights(order: Order) -> list[float]:
    """Same rule as clean/dedup.py: list-price weights, implied unit price if missing."""
    total_qty = sum(line.qty for line in order.lines)
    if total_qty <= 0:
        return [1.0 / len(order.lines)] * len(order.lines)
    implied = order.amount / total_qty
    values = [
        ((line.list_price if line.list_price is not None else implied) * line.qty)
        for line in order.lines
    ]
    total = sum(values)
    if total <= 0:
        return [line.qty / total_qty for line in order.lines]
    return [v / total for v in values]


def gen_services(rng: random.Random, period: Period, orders: list[Order]) -> list[Service]:
    services: list[Service] = []
    seq = 0
    for order in sorted(orders, key=lambda o: o.placed_at):
        if order.deleted or order.amount <= 0:
            continue
        rate = period.as_rate
        if any(line.sku.variant == "X9" for line in order.lines):
            rate *= 1.45
        if order.status in {"等待出库", "待收货"}:
            rate *= 0.25
        if rng.random() >= rate:
            continue

        applied_at = order.placed_at + _sample_lag(rng) + timedelta(hours=rng.uniform(0, 20))
        if applied_at > period.as_cutoff:
            continue

        seq += 1
        expectation = _weighted(rng, _EXPECTATIONS)
        reason_l1 = _weighted(rng, _REASONS_L1)
        reason_l2 = _weighted(rng, _REASONS_L2[reason_l1])

        weights = line_weights(order)
        line_index = _weighted_index(rng, weights)
        line = order.lines[line_index]
        qty = min(line.qty, 1 if rng.random() < 0.9 else line.qty)
        goods_amount = round(order.amount * weights[line_index], 2)

        if expectation in {"换货", "维修", "补发"}:
            refund = 0.0
        elif expectation == "仅退款":
            refund = round(goods_amount * rng.uniform(0.3, 1.0), 2)
        else:
            refund = round(goods_amount * rng.uniform(0.6, 1.0), 2)

        as_status = _weighted(rng, _AS_STATUS)
        process_result = _weighted(rng, _PROCESS_RESULT[expectation])
        if as_status in {"取消", "已关闭"}:
            process_result = "已关闭"
            refund = 0.0
        elif as_status in {"处理中", "待审核"}:
            refund = 0.0

        province, city = _PLACES[seq % len(_PLACES)]
        services.append(
            Service(
                # period digit prefix keeps ids unique across the two exports
                service_id=f"AS{period.id[-1]}{applied_at:%Y%m%d}{seq:05d}",
                order=order,
                line_index=line_index,
                applied_at=applied_at,
                status=as_status,
                expectation=expectation,
                reason_l1=reason_l1,
                reason_l2=reason_l2,
                return_method=_weighted(rng, _RETURN_METHOD),
                audit_result=_weighted(rng, _AUDIT_RESULT),
                process_result=process_result,
                auto_audit=_weighted(rng, _AUTO_AUDIT),
                flash_refund=_weighted(rng, _FLASH) if expectation != "维修" else "否",
                outbound=_weighted(rng, _OUTBOUND),
                qty=qty,
                goods_amount=goods_amount,
                refund_amount=refund,
                province=province,
                city=city,
            )
        )
    return services


def aftersales_rows(services: list[Service]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for service in services:
        order = service.order
        line = order.lines[service.line_index]
        audited = service.applied_at + timedelta(hours=6, minutes=13)
        received = (
            service.applied_at + timedelta(days=3, hours=2)
            if service.expectation in {"退货", "换货", "维修"}
            else None
        )
        picked = (
            service.applied_at + timedelta(days=1, hours=4)
            if service.return_method == "上门取件"
            else None
        )
        rows.append(
            [
                service.service_id,
                order.order_id,
                _fmt(service.applied_at),
                _fmt(audited),
                _fmt(received),
                _fmt(picked),
                service.status,
                service.expectation,
                service.reason_l1,
                service.reason_l2,
                service.return_method,
                service.audit_result,
                service.process_result,
                service.auto_audit,
                service.flash_refund,
                service.outbound,
                line.sku.sku_id,
                line.sku.name,
                service.qty,
                service.goods_amount,
                service.refund_amount,
                service.province,
                service.city,
            ]
        )
    rows.sort(key=lambda r: r[2])
    return rows


# ---------------------------------------------------------------------------
# Traffic (GBK, extra edge case D-19)
# ---------------------------------------------------------------------------
def traffic_rows(orders: list[Order], period: Period) -> list[list[Any]]:
    per_day: dict[date, int] = {day: 0 for day in _days(period)}
    for order in orders:
        per_day[order.placed_at.date()] = per_day.get(order.placed_at.date(), 0) + 1
    rows: list[list[Any]] = []
    for day in _days(period):
        n = per_day[day]
        visitors = int(n * 14 + 12 + (day.day * 7) % 23)
        rows.append(
            [
                day.strftime("%Y-%m-%d"),
                visitors,
                int(visitors * 3.2),
                int(visitors * 0.09),
                n,
            ]
        )
    return rows


# ---------------------------------------------------------------------------
# xlsx writing (deterministic bytes)
# ---------------------------------------------------------------------------
_CORE_MODIFIED_RE = re.compile(
    rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)"
)


def _normalize_zip(blob: bytes) -> bytes:
    """Rewrite the xlsx zip with fixed entry timestamps so bytes are reproducible.

    openpyxl stamps ``dcterms:modified`` with the wall clock inside ``save()``, after
    the caller has set ``workbook.properties``, so the value is pinned here instead.
    """
    stamp = FIXED_TS.strftime("%Y-%m-%dT%H:%M:%SZ").encode("ascii")
    source = zipfile.ZipFile(io.BytesIO(blob))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dest:
        for info in source.infolist():
            payload = source.read(info.filename)
            if info.filename == "docProps/core.xml":
                payload = _CORE_MODIFIED_RE.sub(
                    rb"\g<1>" + stamp + rb"\g<2>", payload
                )
            new_info = zipfile.ZipInfo(info.filename, date_time=(1980, 1, 1, 0, 0, 0))
            new_info.compress_type = zipfile.ZIP_DEFLATED
            new_info.external_attr = info.external_attr
            dest.writestr(new_info, payload)
    source.close()
    return out.getvalue()


def _xlsx_bytes(
    sheet_title: str,
    columns: list[str],
    rows: list[list[Any]],
    *,
    banner: str | None = None,
) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_title

    if banner is not None:
        sheet.append([banner])
        sheet.merge_cells(
            start_row=1, start_column=1, end_row=1, end_column=max(1, len(columns))
        )
        sheet.cell(row=1, column=1).font = Font(bold=True)

    sheet.append(columns)
    header_row = sheet.max_row
    for row in rows:
        sheet.append(row)

    formats: dict[int, str] = {}
    for index, name in enumerate(columns, start=1):
        if name in MONEY_COLUMNS:
            formats[index] = "#,##0.00"
        elif name in INT_COLUMNS:
            formats[index] = "0"
        elif name in TEXT_COLUMNS:
            formats[index] = "@"

    widths: dict[int, int] = {}
    for index, name in enumerate(columns, start=1):
        width = _visual_len(name)
        for row in rows[:200]:
            width = max(width, _visual_len(row[index - 1]))
        widths[index] = min(42, max(8, width + 2))

    for index in range(1, len(columns) + 1):
        letter = get_column_letter(index)
        sheet.column_dimensions[letter].width = widths[index]
        fmt = formats.get(index)
        if fmt is None:
            continue
        for row_index in range(header_row + 1, header_row + 1 + len(rows)):
            sheet.cell(row=row_index, column=index).number_format = fmt

    sheet.freeze_panes = f"A{header_row + 1}"

    props = workbook.properties
    props.creator = "jdreport fixture"
    props.lastModifiedBy = "jdreport fixture"
    props.created = FIXED_TS
    props.modified = FIXED_TS
    props.title = sheet_title

    buffer = io.BytesIO()
    workbook.save(buffer)
    return _normalize_zip(buffer.getvalue())


def _visual_len(value: Any) -> int:
    text = "" if value is None else str(value)
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in text)


# ---------------------------------------------------------------------------
# Encryption (deterministic, DECISIONS D-11)
# ---------------------------------------------------------------------------
def encrypt_xlsx(plain: bytes, password: str, *, seed: int) -> bytes:
    from msoffcrypto.method import ecma376_agile as agile
    from msoffcrypto.method.container import ecma376_encrypted as container

    rng = random.Random(seed ^ 0x5EED5EED)

    class _SeededSecrets:
        @staticmethod
        def token_bytes(nbytes: int = 32) -> bytes:
            return bytes(rng.getrandbits(8) for _ in range(nbytes))

        @staticmethod
        def token_hex(nbytes: int = 32) -> str:
            return _SeededSecrets.token_bytes(nbytes).hex()

    original_secrets = agile.secrets
    original_d2f = getattr(container, "datetime2filetime", None)
    agile.secrets = _SeededSecrets  # type: ignore[assignment]
    if original_d2f is not None:
        container.datetime2filetime = lambda _dt: FIXED_FILETIME  # type: ignore[assignment]
    try:
        return agile.ECMA376Agile.encrypt(password, io.BytesIO(plain))
    finally:
        agile.secrets = original_secrets  # type: ignore[assignment]
        if original_d2f is not None:
            container.datetime2filetime = original_d2f  # type: ignore[assignment]


def decrypt_xlsx(raw: bytes, password: str) -> bytes:
    import msoffcrypto

    stream = io.BytesIO(raw)
    office = msoffcrypto.OfficeFile(stream)
    if not office.is_encrypted():
        return raw
    office.load_key(password=password)
    out = io.BytesIO()
    office.decrypt(out)
    return out.getvalue()


def _is_encrypted_blob(raw: bytes) -> bool:
    return raw[:4] == bytes.fromhex(ENCRYPTED_MAGIC)


# ---------------------------------------------------------------------------
# Universe
# ---------------------------------------------------------------------------
@dataclass
class Universe:
    catalog: list[Sku]
    orders: dict[str, list[Order]]
    services: dict[str, list[Service]]

    def stats(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for period in PERIODS:
            orders = self.orders[period.id]
            services = self.services[period.id]
            out[period.id] = {
                "orders": len(orders),
                "rows": sum(o.n_lines for o in orders),
                "gmv": round(sum(o.amount for o in orders if not o.deleted), 2),
                "buyers": len({o.buyer for o in orders}),
                "skus": len({line.sku.sku_id for o in orders for line in o.lines}),
                "services": len(services),
                "window_days": (period.end - period.start).days + 1,
                "promo_days": _promo_days(period),
                "holiday_days": _holiday_days(period),
            }
        return out


def _promo_days(period: Period) -> int:
    days = _days(period)
    return sum(
        1 for day in days if any(p.start <= day <= p.end for p in PROMO_PHASES)
    )


def _holiday_days(period: Period) -> int:
    return sum(1 for day in _days(period) if HOLIDAY_START <= day <= HOLIDAY_END)


def build_universe(seed: int = SEED) -> Universe:
    rng = random.Random(seed)
    namer = _Namer()
    catalog = build_catalog()

    p1_orders = _gen_orders(
        rng, P1, catalog, namer,
        earlier_buyers=None, id_prefix="29", seq_start=0,
    )
    p1_buyers = sorted({o.buyer for o in p1_orders})
    p2_orders = _gen_orders(
        rng, P2, catalog, namer,
        earlier_buyers=p1_buyers, id_prefix="30", seq_start=0,
    )

    p1_services = gen_services(rng, P1, p1_orders)
    p2_services = gen_services(rng, P2, p2_orders)

    return Universe(
        catalog=catalog,
        orders={"P1": p1_orders, "P2": p2_orders},
        services={"P1": p1_services, "P2": p2_services},
    )


@dataclass
class FilePlan:
    name: str
    slot: str
    sheet: str
    header_row: int
    rows: list[list[Any]]
    columns: list[str]
    banner: str | None = None
    encrypt: bool = False
    encoding: str = "utf-8"
    period: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def plan_files(universe: Universe) -> list[FilePlan]:
    p1_rows = sales_rows(universe.orders["P1"])
    p2_rows = sales_rows(universe.orders["P2"])

    # trap 1: P1's file also contains 10-24, copied verbatim from P2's export
    overlap = [row for row in p2_rows if row[1].startswith(OVERLAP_DAY.isoformat())]
    p1_file_rows = sorted(p1_rows + overlap, key=lambda r: r[1])

    return [
        FilePlan(
            name="sales_2026-09-24_2026-10-24.xlsx",
            slot="sales",
            sheet="订单明细",
            header_row=1,
            rows=p1_file_rows,
            columns=SALES_COLUMNS,
            encrypt=True,
            period="P1",
            extra={"overlap_rows": len(overlap)},
        ),
        FilePlan(
            name="sales_2026-10-24_2026-11-23.xlsx",
            slot="sales",
            sheet="订单明细",
            header_row=1,
            rows=p2_rows,
            columns=SALES_COLUMNS,
            period="P2",
        ),
        FilePlan(
            name="aftersales_2026-09-24_2026-10-24.xlsx",
            slot="aftersales",
            sheet="售后明细",
            header_row=2,
            rows=aftersales_rows(universe.services["P1"]),
            columns=AFTERSALES_COLUMNS,
            banner="售后明细导出 2026-10-24 15:50（共 1 页）",
            period="P1",
        ),
        FilePlan(
            name="aftersales_2026-10-24_2026-11-13.xlsx",
            slot="aftersales",
            sheet="售后明细",
            header_row=2,
            rows=aftersales_rows(universe.services["P2"]),
            columns=AFTERSALES_COLUMNS,
            banner="售后明细导出 2026-11-13 15:50（共 1 页）",
            period="P2",
        ),
        FilePlan(
            name="traffic_2026-10-24_2026-11-23.csv",
            slot="traffic",
            sheet="",
            header_row=1,
            rows=traffic_rows(universe.orders["P2"], P2),
            columns=TRAFFIC_COLUMNS,
            encoding="gbk",
            period="P2",
        ),
    ]


def write_files(plans: list[FilePlan], out_dir: Path, seed: int) -> list[dict[str, Any]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    meta: list[dict[str, Any]] = []
    for plan in plans:
        path = out_dir / plan.name
        if plan.encoding == "gbk":
            buffer = io.StringIO()
            writer = csv.writer(buffer, lineterminator="\r\n")
            writer.writerow(plan.columns)
            writer.writerows(plan.rows)
            payload = buffer.getvalue().encode(plan.encoding)
        else:
            payload = _xlsx_bytes(
                plan.sheet, plan.columns, plan.rows, banner=plan.banner
            )
            if plan.encrypt:
                payload = encrypt_xlsx(payload, PASSWORD, seed=seed)
        path.write_bytes(payload)
        meta.append(
            {
                "name": plan.name,
                "slot": plan.slot,
                "period": plan.period,
                "bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
                "rows": len(plan.rows),
                "columns": plan.columns,
                "header_row": plan.header_row,
                "encrypted": plan.encrypt,
                "encoding": plan.encoding,
            }
        )
    return meta


# ---------------------------------------------------------------------------
# Verification — proves the fixture contains the traps it claims
# ---------------------------------------------------------------------------
def _read_rows(path: Path, password: str | None = None) -> list[list[Any]]:
    raw = path.read_bytes()
    if _is_encrypted_blob(raw):
        if password is None:
            raise FixtureError(f"{path.name}: encrypted file, password required")
        raw = decrypt_xlsx(raw, password)
    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    try:
        sheet = workbook.worksheets[0]
        rows = [list(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()
    while rows and all(v in (None, "") for v in rows[-1]):
        rows.pop()
    return rows


def _read_csv_rows(path: Path, encoding: str) -> list[list[str]]:
    with path.open("r", encoding=encoding, newline="") as handle:
        return [row for row in csv.reader(handle)]


def _col(columns: list[str], name: str) -> int:
    return columns.index(name)


class _Checker:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []

    def ok(self, check_id: str, detail: str, **facts: Any) -> None:
        self.checks.append({"id": check_id, "ok": True, "detail": detail, **facts})

    def fail(self, check_id: str, detail: str) -> None:
        self.checks.append({"id": check_id, "ok": False, "detail": detail})

    def expect(self, check_id: str, condition: bool, detail: str, **facts: Any) -> None:
        if condition:
            self.ok(check_id, detail, **facts)
        else:
            self.fail(check_id, detail)

    @property
    def failures(self) -> list[dict[str, Any]]:
        return [c for c in self.checks if not c["ok"]]


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value)
    text = re.sub(r"[（(][^）)]*[）)]", "", text).replace(",", "").strip()
    try:
        return float(text)
    except ValueError:
        return None


_TRAILING_NOTE = re.compile(r"^\s*-?\d+(?:\.\d+)?\s*[（(].*[）)]\s*$")


def verify(out_dir: Path, *, verbose: bool = False) -> dict[str, Any]:
    checker = _Checker()
    files = {p.name: p for p in sorted(out_dir.glob("*")) if p.is_file()}
    expected = {
        "sales_2026-09-24_2026-10-24.xlsx",
        "sales_2026-10-24_2026-11-23.xlsx",
        "aftersales_2026-09-24_2026-10-24.xlsx",
        "aftersales_2026-10-24_2026-11-13.xlsx",
        "traffic_2026-10-24_2026-11-23.csv",
    }
    checker.expect(
        "files.present",
        expected.issubset(files),
        f"missing={sorted(expected - set(files))}",
        files=sorted(files),
    )

    total_bytes = sum(p.stat().st_size for p in files.values())
    checker.expect(
        "files.size",
        total_bytes < 2 * 1024 * 1024,
        f"total={total_bytes} bytes (< 2 MiB)",
        total_bytes=total_bytes,
    )

    # ---- trap 7: encryption -------------------------------------------------
    enc_name = "sales_2026-09-24_2026-10-24.xlsx"
    enc_path = out_dir / enc_name
    raw = enc_path.read_bytes()
    checker.expect(
        "trap.encrypted_file/magic",
        raw[:4] == bytes.fromhex(ENCRYPTED_MAGIC),
        f"magic={raw[:4].hex()}",
    )
    import msoffcrypto

    checker.expect(
        "trap.encrypted_file/detected",
        msoffcrypto.OfficeFile(io.BytesIO(raw)).is_encrypted(),
        "msoffcrypto reports is_encrypted()=True",
    )
    try:
        plain = decrypt_xlsx(raw, PASSWORD)
        checker.ok("trap.encrypted_file/decrypt", f"decrypted {len(plain)} bytes")
    except Exception as exc:  # noqa: BLE001 - any failure is the finding
        checker.fail("trap.encrypted_file/decrypt", f"{type(exc).__name__}: {exc}")
        plain = b""
    if plain:
        import zipfile as _zip

        checker.expect(
            "trap.encrypted_file/plaintext",
            _zip.is_zipfile(io.BytesIO(plain)),
            "decrypted payload is a zip (xlsx)",
        )
    try:
        decrypt_xlsx(raw, "definitely-not-the-password")
    except Exception:  # noqa: BLE001
        checker.ok("trap.encrypted_file/wrong_password", "wrong password rejected")
    else:
        checker.fail("trap.encrypted_file/wrong_password", "wrong password was accepted")

    # ---- read everything ----------------------------------------------------
    p1_raw = _read_rows(enc_path, password=PASSWORD)
    p2_raw = _read_rows(out_dir / "sales_2026-10-24_2026-11-23.xlsx")
    as1_raw = _read_rows(out_dir / "aftersales_2026-09-24_2026-10-24.xlsx")
    as2_raw = _read_rows(out_dir / "aftersales_2026-10-24_2026-11-13.xlsx")
    traffic_raw = _read_csv_rows(out_dir / "traffic_2026-10-24_2026-11-23.csv", "gbk")

    # ---- headers ------------------------------------------------------------
    checker.expect(
        "header.sales.row1",
        p1_raw[0] == SALES_COLUMNS and p2_raw[0] == SALES_COLUMNS,
        "both sales files have the full header on row 1",
    )
    banner_cells = [v for v in as1_raw[0] if v not in (None, "")]
    checker.expect(
        "trap.header_offset/banner",
        len(banner_cells) == 1,
        f"after-sales row 1 has {len(banner_cells)} populated cell(s) (merged banner)",
        banner=str(banner_cells[0]) if banner_cells else None,
    )
    checker.expect(
        "trap.header_offset/header_at_2",
        as1_raw[1] == AFTERSALES_COLUMNS and as2_raw[1] == AFTERSALES_COLUMNS,
        "after-sales header is row 2 in both files",
    )
    checker.expect(
        "header.traffic",
        traffic_raw[0] == TRAFFIC_COLUMNS,
        "traffic CSV header matches the profile",
    )
    checker.expect(
        "traffic.gbk",
        _read_csv_rows(out_dir / "traffic_2026-10-24_2026-11-23.csv", "gbk")[1][0]
        == "2026-10-24",
        "GBK traffic CSV decodes (extra edge case, D-19)",
    )

    p1 = p1_raw[1:]
    p2 = p2_raw[1:]
    as1 = as1_raw[2:]
    as2 = as2_raw[2:]

    # ---- trap 1: duplicated day across files --------------------------------
    day = OVERLAP_DAY.isoformat()
    p1_overlap = [row for row in p1 if str(row[1]).startswith(day)]
    p2_overlap = [row for row in p2 if str(row[1]).startswith(day)]
    checker.expect(
        "trap.dup_day_across_files/identical",
        p1_overlap == p2_overlap and len(p1_overlap) > 0,
        f"{day}: {len(p1_overlap)} rows in P1 file, {len(p2_overlap)} in P2 file, identical={p1_overlap == p2_overlap}",
        rows=len(p1_overlap),
    )
    p1_window = [row for row in p1 if str(row[1])[:10] <= P1.end.isoformat()]
    checker.expect(
        "trap.dup_day_across_files/impact",
        len(p1_window) == len(p1) - len(p1_overlap),
        f"dropping the duplicate day removes {len(p1_overlap)} of {len(p1)} P1 rows",
    )

    # ---- trap 2: multi-line orders sharing one order amount ----------------
    for label, rows in (("P1", p1), ("P2", p2)):
        by_id: dict[str, list[list[Any]]] = {}
        for row in rows:
            by_id.setdefault(str(row[0]), []).append(row)
        multi = {oid: group for oid, group in by_id.items() if len(group) > 1}
        shared = {
            oid: group
            for oid, group in multi.items()
            if len({str(row[_col(SALES_COLUMNS, "订单金额")]) for row in group}) == 1
        }
        max_lines = max((len(g) for g in multi.values()), default=0)
        checker.expect(
            f"trap.multi_sku_amount_dup/{label}",
            len(multi) >= MULTI_SKU_FLOOR
            and len(shared) == len(multi)
            and max_lines >= 3
            and len(multi) / len(by_id) >= 0.008,
            f"{len(multi)} multi-line orders ({len(multi) / len(by_id):.2%} of {len(by_id)}), "
            f"all sharing one amount, max {max_lines} lines",
            multi_orders=len(multi),
            rate=round(len(multi) / len(by_id), 5),
        )

    # ---- trap 3: numeric value with a bracketed note -----------------------
    for label, rows in (("P1", p1), ("P2", p2)):
        amount_idx = _col(SALES_COLUMNS, "订单金额")
        noisy = [row for row in rows if isinstance(row[amount_idx], str)
                 and _TRAILING_NOTE.match(str(row[amount_idx]))]
        orders_with_noise = {str(row[0]) for row in noisy}
        rate = len(orders_with_noise) / len({str(row[0]) for row in rows})
        parseable = all(_num(row[amount_idx]) is not None for row in noisy)
        checker.expect(
            f"trap.numeric_with_text/{label}",
            0.005 <= rate <= 0.02 and parseable and noisy,
            f"{len(orders_with_noise)} orders with text-annotated amount ({rate:.2%}), "
            f"{len(noisy)} rows, all parseable after stripping",
            rate=round(rate, 5),
            rows=len(noisy),
        )

    # ---- trap 4: deleted prefix, half of them zeroed -----------------------
    for label, rows in (("P1", p1), ("P2", p2)):
        status_idx = _col(SALES_COLUMNS, "订单状态")
        amount_idx = _col(SALES_COLUMNS, "订单金额")
        deleted = [row for row in rows if str(row[status_idx]).startswith(("(删除)", "（删除）"))]
        rate = len(deleted) / len(rows)
        zero_share = (
            sum(1 for row in deleted if _num(row[amount_idx]) == 0.0) / len(deleted)
            if deleted
            else 0.0
        )
        # p=0.10 over ~1.2k rows: sd ≈ 0.9%, so ±3% is a ~3σ band, not a point test
        checker.expect(
            f"trap.deleted_status_prefix/{label}",
            0.07 <= rate <= 0.13 and 0.40 <= zero_share <= 0.60,
            f"{len(deleted)}/{len(rows)} rows deleted ({rate:.2%}), {zero_share:.0%} of them zeroed",
            rate=round(rate, 5),
            zero_share=round(zero_share, 5),
        )

    # ---- trap 6: right censoring ------------------------------------------
    applied_1 = max(datetime.fromisoformat(str(row[2])) for row in as1)
    applied_2 = max(datetime.fromisoformat(str(row[2])) for row in as2)
    checker.expect(
        "trap.aftersales_right_censor/P1",
        applied_1 <= P1.as_cutoff and (P1.as_cutoff.date() - P1.end).days == 1,
        f"P1 export cut at {applied_1} (cutoff {P1.as_cutoff}), sales end {P1.end}",
    )
    gap_days = (P2.end - P2.as_cutoff.date()).days
    checker.expect(
        "trap.aftersales_right_censor/P2",
        applied_2 <= P2.as_cutoff and gap_days == 10,
        f"P2 export cut at {applied_2} (cutoff {P2.as_cutoff}), sales end {P2.end}, gap {gap_days}d",
        gap_days=gap_days,
    )
    horizon_end = P2.as_cutoff.date() + timedelta(days=15)
    checker.expect(
        "trap.aftersales_right_censor/horizon",
        horizon_end > P2.end,
        f"cutoff+15d = {horizon_end} > window end {P2.end}, so aftersales must be estimated",
    )
    in_flight = [
        row for row in p2
        if str(row[_col(SALES_COLUMNS, "订单状态")]).replace("(删除)", "")
        in {"等待出库", "待收货"}
    ]
    checker.expect(
        "trap.aftersales_right_censor/proxy",
        0 < len(in_flight) / len(p2) < 0.15,
        f"{len(in_flight) / len(p2):.2%} of P2 rows are not yet received (sales-side proxy)",
        share=round(len(in_flight) / len(p2), 5),
    )

    # ---- trap 8: comparability -------------------------------------------
    p1_days = (P1.end - P1.start).days + 1
    p2_days = (P2.end - P2.start).days + 1
    checker.expect(
        "trap.comparability/window_days",
        (p1_days, p2_days) == (30, 31),
        f"P1 {p1_days}d vs P2 {p2_days}d",
    )
    checker.expect(
        "trap.comparability/promo_days",
        _promo_days(P1) == 0 and _promo_days(P2) == 21,
        f"promo days: P1 {_promo_days(P1)}, P2 {_promo_days(P2)}",
    )
    checker.expect(
        "trap.comparability/holiday_days",
        _holiday_days(P1) == 7 and _holiday_days(P2) == 0,
        f"holiday days: P1 {_holiday_days(P1)}, P2 {_holiday_days(P2)}",
    )

    # ---- privacy ---------------------------------------------------------
    pii_columns = ["客户姓名", "客户地址", "联系电话", "虚拟号过期时间"]
    phone = re.compile(r"1[3-9]\d{9}")
    checker.expect(
        "privacy.pii_column/present",
        all(col in SALES_COLUMNS for col in pii_columns)
        and all(phone.fullmatch(str(row[_col(SALES_COLUMNS, "联系电话")])) for row in p1[:50]),
        "PII columns present with obviously fake values (so dropping them is observable)",
    )
    text_blob = json.dumps([p1[:20], p2[:20], as1[:20], as2[:20]], ensure_ascii=False)
    hits = [token for token in REAL_BRAND_DENYLIST if token in text_blob]
    checker.expect(
        "privacy.no_real_brand",
        not hits,
        f"denylist hits: {hits}",
    )

    # ---- structural integrity -------------------------------------------
    checker.expect(
        "ids.text",
        all(isinstance(row[0], str) and row[0].isdigit() and len(row[0]) == 17 for row in p1 + p2),
        "all 订单号 are 17-digit text",
    )
    for label, rows in (("P1", p1), ("P2", p2)):
        by_id: dict[str, list[list[Any]]] = {}
        for row in rows:
            by_id.setdefault(str(row[0]), []).append(row)
        amount_idx = _col(SALES_COLUMNS, "订单金额")
        recv_idx = _col(SALES_COLUMNS, "商家应收")
        qty_idx = _col(SALES_COLUMNS, "订购数量")
        bad = []
        for oid, group in by_id.items():
            amounts = {_num(row[amount_idx]) for row in group}
            recvs = {_num(row[recv_idx]) for row in group}
            if len(amounts) != 1 or len(recvs) != 1:
                bad.append(oid)
            if any((_num(row[qty_idx]) or 0) < 1 for row in group):
                bad.append(oid)
        checker.expect(
            f"orders.consistent/{label}",
            not bad,
            f"{len(by_id)} orders, inconsistent rows: {len(bad)}",
        )
        checker.expect(
            f"orders.deleted/{label}",
            any("(删除)" in str(row[_col(SALES_COLUMNS, "订单状态")]) for row in rows),
            "deleted prefix present",
        )

    # ---- after-sales referential integrity ------------------------------
    for label, sales_rows_, as_rows in (("P1", p1, as1), ("P2", p2, as2)):
        order_ids = {str(row[0]) for row in sales_rows_}
        missing = [row[1] for row in as_rows if str(row[1]) not in order_ids]
        checker.expect(
            f"aftersales.referential/{label}",
            not missing,
            f"{len(as_rows)} services, {len(missing)} unknown orders",
        )
        checker.expect(
            f"aftersales.nonempty/{label}",
            len(as_rows) > 20,
            f"{len(as_rows)} services in {label}",
        )
        ids = [str(row[0]) for row in as_rows]
        checker.expect(
            f"aftersales.unique_ids/{label}",
            len(ids) == len(set(ids)),
            "service ids unique",
        )

    # ---- blank list price edge case --------------------------------------
    list_idx = _col(SALES_COLUMNS, "京东价")
    blank = [row for row in p2 if row[list_idx] in (None, "")]
    checker.expect(
        "edge.blank_list_price",
        3 <= len(blank) <= 5,
        f"{len(blank)} P2 rows with a blank 京东价 (D-19)",
        rows=len(blank),
    )
    placed_idx = _col(SALES_COLUMNS, "下单时间")
    # P1's file also carries P2's 2026-10-24 rows (trap 4.1), and the blank-price
    # edge case is a P2 story.  Assert the OUT-OF-WINDOW part of P1 is clean.
    p1_own_window = [
        row for row in p1 if str(row[placed_idx])[:10] < "2026-10-24"
    ]
    checker.expect(
        "edge.blank_list_price/p1_none",
        p1_own_window and not [row for row in p1_own_window if row[list_idx] in (None, "")],
        f"P1 rows outside the overlap day ({len(p1_own_window)}) have no blank list prices",
        rows=len(p1_own_window),
    )

    # ---- profile cross-check --------------------------------------------
    profile_facts = _check_profile(checker, p1 + p2, as1 + as2)

    result = {
        "checks": checker.checks,
        "failures": checker.failures,
        "profile": profile_facts,
        "inventory": {
            name: {
                "bytes": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
            for name, path in files.items()
        },
    }
    if verbose:
        for check in checker.checks:
            mark = "ok  " if check["ok"] else "FAIL"
            print(f"  [{mark}] {check['id']}: {check['detail']}")
    return result


def _check_profile(
    checker: _Checker, sales: list[list[Any]], aftersales: list[list[Any]]
) -> dict[str, Any]:
    try:
        import yaml
    except ImportError:  # pragma: no cover - PyYAML is a hard dependency of the package
        checker.ok("profile.skipped", "PyYAML not installed; profile cross-check skipped")
        return {}

    if not PROFILE_PATH.exists():
        checker.fail("profile.exists", f"{PROFILE_PATH} not found")
        return {}
    profile = yaml.safe_load(PROFILE_PATH.read_text(encoding="utf-8"))
    facts: dict[str, Any] = {"profile_id": profile.get("profile_id")}
    checker.ok("profile.exists", f"{PROFILE_PATH.name}: {profile.get('profile_id')}")

    # aliases unique per slot
    dupes: list[str] = []
    for slot_name, slot in profile["fields"].items():
        seen: dict[str, str] = {}
        for field_name, spec in slot.items():
            for alias in spec.get("aliases", []):
                if alias in seen:
                    dupes.append(f"{slot_name}:{alias} ({seen[alias]} vs {field_name})")
                seen[alias] = field_name
    checker.expect("profile.aliases_unique", not dupes, f"duplicates: {dupes}")

    # every generated column is either a known field alias or a declared PII drop
    sales_aliases = {
        alias for spec in profile["fields"]["sales"].values() for alias in spec["aliases"]
    }
    pii = set(profile["privacy"]["drop_columns"]["sales"])
    unmapped = [col for col in SALES_COLUMNS if col not in sales_aliases | pii]
    checker.expect(
        "profile.sales_columns_covered",
        not unmapped,
        f"unmapped sales columns: {unmapped}",
    )
    as_aliases = {
        alias
        for spec in profile["fields"]["aftersales"].values()
        for alias in spec["aliases"]
    }
    as_unmapped = [col for col in AFTERSALES_COLUMNS if col not in as_aliases]
    checker.expect(
        "profile.aftersales_columns_covered",
        not as_unmapped,
        f"unmapped after-sales columns: {as_unmapped}",
    )

    # variant regex extracts exactly the three intended variants
    variant_spec = profile["dimensions"]["variant"]["extract"]
    pattern = re.compile(variant_spec["pattern"])
    names = {str(row[_col(SALES_COLUMNS, "商品名称")]) for row in sales}
    variants: set[str] = set()
    misses: list[str] = []
    for name in names:
        match = pattern.search(name)
        if not match:
            misses.append(name)
        else:
            variants.add(re.sub(r"\s+", " ", match.group(variant_spec.get("group", 1))).strip())
    checker.expect(
        "profile.variant_regex",
        not misses and variants == {"A1", "A2 Pro", "X9"},
        f"extracted {sorted(variants)}, misses={misses}",
        variants=sorted(variants),
    )
    facts["variants"] = sorted(variants)

    # brand dictionary covers every title
    brand_spec = profile["dimensions"]["brand"]["extract"]
    entries = brand_spec["entries"]
    unbranded = [
        name for name in names if not any(name.startswith(token) for token in entries)
    ]
    checker.expect(
        "profile.brand_dictionary",
        not unbranded,
        f"titles without a dictionary brand: {unbranded[:3]}",
    )

    # price bands cover every price exactly once
    bins = profile["price_bands"]["bins"]
    prices = [
        _num(row[_col(SALES_COLUMNS, "京东价")])
        for row in sales
        if _num(row[_col(SALES_COLUMNS, "京东价")]) is not None
    ]
    uncovered = [
        price
        for price in set(prices)
        if sum(
            1
            for b in bins
            if (b.get("min") is None or price >= b["min"])
            and (b.get("max") is None or price < b["max"])
        )
        != 1
    ]
    checker.expect(
        "profile.price_bands",
        not uncovered,
        f"prices outside/ambiguous: {sorted(uncovered)}",
    )

    # promo calendar matches the generator
    phases = profile["promo_calendar"]["events"][0]["phases"]
    profile_phases = [
        (p["id"], date.fromisoformat(str(p["start"])), date.fromisoformat(str(p["end"])))
        for p in phases
    ]
    gen_phases = [(p.id, p.start, p.end) for p in PROMO_PHASES]
    checker.expect(
        "profile.promo_calendar",
        profile_phases == gen_phases,
        f"profile={profile_phases} generator={gen_phases}",
    )

    holidays = profile["holidays"]
    profile_holidays = [
        (date.fromisoformat(str(h["start"])), date.fromisoformat(str(h["end"])))
        for h in holidays
    ]
    checker.expect(
        "profile.holidays",
        profile_holidays == [(HOLIDAY_START, HOLIDAY_END)],
        f"profile={profile_holidays}",
    )
    return facts


# ---------------------------------------------------------------------------
# Manifest + human-readable fixture docs
# ---------------------------------------------------------------------------
def _trap_inventory(checks: list[dict[str, Any]]) -> dict[str, Any]:
    traps: dict[str, Any] = {}
    for check in checks:
        if not check["id"].startswith(("trap.", "privacy.", "edge.", "header.")):
            continue
        trap_id = check["id"].split("/")[0]
        traps.setdefault(trap_id, {"ok": True, "details": []})
        traps[trap_id]["ok"] = traps[trap_id]["ok"] and check["ok"]
        traps[trap_id]["details"].append(check["detail"])
    return traps


def write_manifest(
    out_dir: Path,
    *,
    seed: int,
    meta: list[dict[str, Any]],
    verification: dict[str, Any],
    stats: dict[str, Any],
) -> dict[str, Any]:
    manifest = {
        "fixture_version": 1,
        "generator": "tools/make_fixture.py",
        "seed": seed,
        "periods": [
            {
                "id": p.id,
                "start": p.start.isoformat(),
                "end": p.end.isoformat(),
                "days": (p.end - p.start).days + 1,
                "promo_days": _promo_days(p),
                "holiday_days": _holiday_days(p),
                "aftersales_cutoff": p.as_cutoff.isoformat(),
            }
            for p in PERIODS
        ],
        "overlap_day": OVERLAP_DAY.isoformat(),
        "files": meta,
        "encryption": {
            "file": "sales_2026-09-24_2026-10-24.xlsx",
            "scheme": "ECMA-376 agile (msoffcrypto)",
            # The value is deliberately absent: test-only, never persisted (D-12).
            "password_source": "tools/make_fixture.py::PASSWORD",
        },
        "traps": _trap_inventory(verification["checks"]),
        "profile": verification["profile"],
        "stats": stats,
    }
    path = out_dir / "fixture_manifest.json"
    path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest


def write_fixture_doc(out_dir: Path, manifest: dict[str, Any]) -> None:
    lines: list[str] = []
    lines.append("# Fixture universe (generated)")
    lines.append("")
    lines.append(
        "Generated by `tools/make_fixture.py`. **Do not edit by hand** — regenerate:"
    )
    lines.append("")
    lines.append("```bash")
    lines.append("python tools/make_fixture.py")
    lines.append("```")
    lines.append("")
    lines.append(
        f"Seed `{manifest['seed']}` · two fictional brands (Lumen, Halcyon) · "
        "water-filter cartridges · all names/addresses/phones are fake."
    )
    lines.append("")
    lines.append("## Periods")
    lines.append("")
    lines.append("| Period | Window | Days | Promo days | Holiday days | After-sales cutoff |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for period in manifest["periods"]:
        lines.append(
            f"| {period['id']} | {period['start']} → {period['end']} | {period['days']} "
            f"| {period['promo_days']} | {period['holiday_days']} "
            f"| {period['aftersales_cutoff']} |"
        )
    lines.append("")
    lines.append("## Files")
    lines.append("")
    lines.append("| File | Slot | Rows | Bytes | sha256 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for item in manifest["files"]:
        lines.append(
            f"| `{item['name']}` | {item['slot']} | {item['rows']} | {item['bytes']} "
            f"| `{item['sha256'][:16]}` |"
        )
    lines.append("")
    lines.append("## Trap inventory (verified on the written files)")
    lines.append("")
    lines.append("| Trap / check | Verified | Evidence |")
    lines.append("| --- | --- | --- |")
    for trap_id, trap in sorted(manifest["traps"].items()):
        detail = "; ".join(trap["details"])
        mark = "yes" if trap["ok"] else "**NO**"
        lines.append(f"| `{trap_id}` | {mark} | {detail} |")
    lines.append("")
    lines.append("## Volumes")
    lines.append("")
    lines.append("| Period | Orders | Order rows | GMV (fixture) | Buyers | SKUs | Services |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for pid, stat in sorted(manifest["stats"].items()):
        lines.append(
            f"| {pid} | {stat['orders']} | {stat['rows']} | {stat['gmv']:.2f} "
            f"| {stat['buyers']} | {stat['skus']} | {stat['services']} |"
        )
    lines.append("")
    lines.append("## Notes")
    lines.append("")
    lines.append(
        "- `sales_2026-09-24_2026-10-24.xlsx` is **encrypted** (trap 7). The password "
        "lives in `tools/make_fixture.py` and the tests only; it is never written here."
    )
    lines.append(
        "- Both sales files contain **2026-10-24** with identical rows (trap 1). The P2 "
        "file is the newer export, so the P1 copy is the one to drop."
    )
    lines.append(
        "- `traffic_*.csv` is **GBK**-encoded with CRLF endings and no BOM (D-19)."
    )
    lines.append(
        "- Four P2 orders have a blank `京东价`; one of them is a two-line order, so the "
        "implied-unit-price rule (D-21) is exercised."
    )
    lines.append(
        "- Regeneration is byte-stable. A changed sha256 means a dependency or the "
        "generator changed: review the diff, then update `fixture_manifest.json`."
    )
    (out_dir / "FIXTURE.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def build(out_dir: Path, seed: int, *, verbose: bool = True) -> dict[str, Any]:
    universe = build_universe(seed)
    plans = plan_files(universe)
    meta = write_files(plans, out_dir, seed)
    stats = universe.stats()

    if verbose:
        for item in meta:
            print(
                f"  wrote {item['name']:<42} {item['rows']:>5} rows "
                f"{item['bytes']:>7} bytes {'(encrypted)' if item['encrypted'] else ''}"
            )

    verification = verify(out_dir, verbose=False)
    manifest = write_manifest(
        out_dir, seed=seed, meta=meta, verification=verification, stats=stats
    )
    write_fixture_doc(out_dir, manifest)

    if verification["failures"]:
        for failure in verification["failures"]:
            print(f"  FAIL {failure['id']}: {failure['detail']}", file=sys.stderr)
        raise FixtureError(
            f"{len(verification['failures'])} fixture check(s) failed; files were written "
            f"to {out_dir} for inspection"
        )
    return manifest


def check_determinism(out_dir: Path, seed: int) -> None:
    """Build twice into throwaway directories; every byte must match."""
    hashes: list[dict[str, str]] = []
    tmp_dirs: list[Path] = []
    try:
        for _ in range(2):
            tmp = Path(tempfile.mkdtemp(prefix="jdreport_fixture_"))
            tmp_dirs.append(tmp)
            build(tmp, seed, verbose=False)
            hashes.append(
                {
                    path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                    for path in sorted(tmp.iterdir())
                    if path.is_file()
                    # the manifest records nothing time-dependent, but hashing it too
                    # is cheap and catches an accidental timestamp
                }
            )
    finally:
        for tmp in tmp_dirs:
            shutil.rmtree(tmp, ignore_errors=True)

    if hashes[0] != hashes[1]:
        differing = sorted(
            name
            for name in set(hashes[0]) | set(hashes[1])
            if hashes[0].get(name) != hashes[1].get(name)
        )
        raise FixtureError(f"non-deterministic output: {differing}")
    print(f"determinism: OK ({len(hashes[0])} files byte-identical across two builds)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory")
    parser.add_argument("--seed", type=int, default=SEED, help="PRNG seed")
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="re-check the existing fixtures without writing anything",
    )
    parser.add_argument(
        "--check-determinism",
        action="store_true",
        help="build twice into temp dirs and compare every byte",
    )
    parser.add_argument("-q", "--quiet", action="store_true")
    args = parser.parse_args(argv)

    if args.verify_only:
        result = verify(args.out, verbose=True)
        if result["failures"]:
            print(f"{len(result['failures'])} check(s) failed", file=sys.stderr)
            return 1
        print(f"all {len(result['checks'])} checks passed")
        return 0

    if args.check_determinism:
        check_determinism(args.out, args.seed)
        return 0

    if not args.quiet:
        print(f"generating fixtures in {args.out} (seed={args.seed})")
    try:
        manifest = build(args.out, args.seed, verbose=not args.quiet)
    except FixtureError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if not args.quiet:
        print(
            f"verified: {len(manifest['traps'])} trap families, "
            f"{sum(len(t['details']) for t in manifest['traps'].values())} checks"
        )
        for pid, stat in sorted(manifest["stats"].items()):
            print(
                f"  {pid}: {stat['orders']} orders / {stat['rows']} rows / "
                f"GMV {stat['gmv']:.2f} / {stat['buyers']} buyers / "
                f"{stat['services']} services"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
