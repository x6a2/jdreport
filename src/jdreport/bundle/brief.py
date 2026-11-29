"""``brief.md`` -- the same facts as one page of markdown.

Why a second rendering of the same numbers: markdown survives being pasted into
a chat, a ticket or a commit message, and it keeps its meaning when the reader
has no browser.  The numbers are the ones in ``facts.json``; this module
formats, never computes.

Like the HTML report it carries no judgement: the only prose is arithmetic and
ordering.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..render.formatting import DASH, Fmt


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(row) + " |")
    return lines


def render_brief(facts: Mapping[str, Any], manifest: Mapping[str, Any], locale: str = "zh-CN") -> str:
    zh = locale.lower().startswith("zh")
    fmt = Fmt(locale)
    periods = list(facts.get("periods") or [])
    ids = [str(period["id"]) for period in periods]
    if not ids:
        return "# (empty)\n"
    prev, cur = ids[0], ids[-1]
    labels = {}
    for period in periods:
        label = period.get("label")
        labels[str(period["id"])] = (
            str(label.get(locale) or label.get("en-US") or period["id"]) if isinstance(label, dict) else str(label)
        )
    sales = {ident: ((facts.get("metrics") or {}).get(ident) or {}).get("sales") or {} for ident in ids}
    after = {ident: (facts.get("aftersales") or {}).get(ident) or {} for ident in ids}
    structure = {ident: ((facts.get("metrics") or {}).get(ident) or {}).get("structure") or {} for ident in ids}
    retention = facts.get("retention") or {}
    decomposition = (facts.get("deltas") or {}).get("decomposition") or {}

    out: list[str] = []
    out.append(f"# {labels[cur]} · " + ("经营简报" if zh else "brief"))
    out.append("")
    out.append(
        f"{labels[prev]}: {fmt.range(periods[0].get('start'), periods[0].get('end'))} "
        f"({fmt.int(periods[0].get('days'))} {'天' if zh else 'days'}) · "
        f"{labels[cur]}: {fmt.range(periods[-1].get('start'), periods[-1].get('end'))} "
        f"({fmt.int(periods[-1].get('days'))} {'天' if zh else 'days'})"
    )
    out.append("")
    if decomposition.get("gmv_pct") is not None:
        if zh:
            out.append(
                f"GMV {fmt.pct(decomposition.get('gmv_pct'), 1, signed=True)}，"
                f"其中订单量贡献 {fmt.pct(decomposition.get('volume_pct'), 1, signed=True)}、"
                f"客单价贡献 {fmt.pct(decomposition.get('price_pct'), 1, signed=True)}、"
                f"交互项 {fmt.pct(decomposition.get('interaction_pct'), 1, signed=True)}。"
            )
        else:
            out.append(
                f"GMV changed {fmt.pct(decomposition.get('gmv_pct'), 1, signed=True)}: "
                f"volume {fmt.pct(decomposition.get('volume_pct'), 1, signed=True)}, "
                f"price per order {fmt.pct(decomposition.get('price_pct'), 1, signed=True)}, "
                f"interaction {fmt.pct(decomposition.get('interaction_pct'), 1, signed=True)}."
            )
        out.append("")

    out.append("## " + ("总量" if zh else "Headline"))
    out.append("")
    out.extend(
        _table(
            [("指标" if zh else "Metric"), labels[prev], labels[cur], ("变化" if zh else "Change")],
            [
                [
                    "GMV",
                    fmt.money(sales[prev].get("gmv")),
                    fmt.money(sales[cur].get("gmv")),
                    fmt.change((facts.get("deltas") or {}).get("gmv"))["text"],
                ],
                [
                    ("订单数" if zh else "Orders"),
                    fmt.int(sales[prev].get("orders")),
                    fmt.int(sales[cur].get("orders")),
                    fmt.change((facts.get("deltas") or {}).get("orders"))["text"],
                ],
                [
                    ("客单价" if zh else "AOV"),
                    fmt.money(sales[prev].get("aov")),
                    fmt.money(sales[cur].get("aov")),
                    fmt.change((facts.get("deltas") or {}).get("aov"))["text"],
                ],
                [
                    ("买家数" if zh else "Buyers"),
                    fmt.int(sales[prev].get("buyers")),
                    fmt.int(sales[cur].get("buyers")),
                    DASH,
                ],
                [
                    ("售后率" if zh else "After-sales rate"),
                    fmt.pct(after[prev].get("as_rate")),
                    fmt.pct(after[cur].get("as_rate")),
                    fmt.change((facts.get("deltas") or {}).get("as_rate"))["text"],
                ],
            ],
        )
    )
    out.append("")

    out.append("## " + ("结构与风险" if zh else "Structure"))
    out.append("")
    out.extend(
        _table(
            [("指标" if zh else "Metric"), labels[prev], labels[cur]],
            [
                [
                    ("SKU 数" if zh else "SKUs"),
                    fmt.int(structure[prev].get("sku_count")),
                    fmt.int(structure[cur].get("sku_count")),
                ],
                [
                    ("TOP 10 SKU 占比" if zh else "Top 10 SKU share"),
                    fmt.pct(structure[prev].get("top10_sku_gmv")),
                    fmt.pct(structure[cur].get("top10_sku_gmv")),
                ],
                [
                    ("让价率" if zh else "Discount rate"),
                    fmt.pct(sales[prev].get("discount_rate")),
                    fmt.pct(sales[cur].get("discount_rate")),
                ],
            ],
        )
    )
    out.append("")

    if retention and "_reason" not in retention:
        out.append("## " + ("用户" if zh else "Customers"))
        out.append("")
        out.append(
            (
                f"跨期回访率 {fmt.pct(retention.get('cross_period_return_rate'))}，"
                f"新买家占比 {fmt.pct(retention.get('new_buyer_share'))}，"
                f"新客单价 {fmt.money(retention.get('new_aov'))}、老客单价 {fmt.money(retention.get('old_aov'))}。"
            )
            if zh
            else (
                f"Returning buyers {fmt.pct(retention.get('cross_period_return_rate'))}; "
                f"new-buyer share {fmt.pct(retention.get('new_buyer_share'))}; "
                f"AOV {fmt.money(retention.get('new_aov'))} new vs {fmt.money(retention.get('old_aov'))} returning."
            )
        )
        out.append("")

    checks = facts.get("checks") or []
    if checks:
        out.append("## " + ("数据体检" if zh else "Data checks"))
        out.append("")
        out.extend(
            _table(
                [("等级" if zh else "Level"), ("检查" if zh else "Check"), ("处理" if zh else "Action")],
                [[str(check.get("level")), str(check.get("id")), str(check.get("action"))] for check in checks],
            )
        )
        out.append("")

    invariants = facts.get("invariants") or []
    if invariants:
        ok = sum(1 for item in invariants if item.get("ok"))
        out.append(
            ("恒等式 {} / {} 通过。" if zh else "Identities: {} of {} hold.").format(ok, len(invariants))
        )
        out.append("")

    if facts.get("nulls"):
        out.append("## " + ("未能计算的指标" if zh else "Not computable"))
        out.append("")
        for item in facts["nulls"]:
            out.append(f"- `{item.get('path')}` — {item.get('reason')}")
        out.append("")

    hashes = manifest.get("facts_hash") or ""
    out.append("---")
    out.append(
        ("事实来源：`facts.json`（{}）；明细见 HTML 报告与 `appendix.xlsx`。" if zh else "Source of truth: `facts.json` ({}); see the HTML report and `appendix.xlsx`.").format(
            hashes[:12]
        )
    )
    out.append("")
    return "\n".join(out)


def write_brief(
    facts: Mapping[str, Any], manifest: Mapping[str, Any], path: Path, locale: str = "zh-CN"
) -> Path:
    path = Path(path)
    path.write_text(render_brief(facts, manifest, locale), encoding="utf-8")
    return path


__all__ = ["render_brief", "write_brief"]
