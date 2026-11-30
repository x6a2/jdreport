# P2 · 经营简报

P1: 2026-09-24 至 2026-10-23 (30 天) · P2: 2026-10-24 至 2026-11-23 (31 天)

GMV +67.5%，其中订单量贡献 +79.2%、客单价贡献 -6.6%、交互项 -5.2%。

## 总量

| 指标 | P1 | P2 | 变化 |
| --- | --- | --- | --- |
| GMV | 126,587.60 元 | 212,021.86 元 | +67.5% ▲ |
| 订单数 | 583 | 1,045 | +79.2% ▲ |
| 客单价 | 217.13 元 | 202.89 元 | -6.6% ▼ |
| 买家数 | 492 | 722 | — |
| 售后率 | 11.5% | 7.8% | -32.6% ▼ |

## 结构与风险

| 指标 | P1 | P2 |
| --- | --- | --- |
| SKU 数 | 9 | 9 |
| TOP 10 SKU 占比 | 12658760.0% | 21202186.0% |
| 让价率 | 7.4% | 14.7% |

## 用户

跨期回访率 51.2%，新买家占比 65.1%，新客单价 306.90 元、老客单价 268.96 元。

## 数据体检

| 等级 | 检查 | 处理 |
| --- | --- | --- |
| warn | trap.encrypted_file | note |
| warn | trap.header_offset | note |
| warn | trap.dup_day_across_files | drop |
| warn | trap.numeric_with_text | note |
| info | trap.deleted_status_prefix | drop |
| info | trap.multi_sku_amount_dup | note |
| block | privacy.pii_column | drop |
| warn | trap.aftersales_right_censor | note |
| warn | trap.comparability | note |

恒等式 12 / 12 通过。

## 未能计算的指标

- `metrics.P1.structure.new_sku_gmv_share` — no earlier period to compare with
- `metrics.P1.structure.churned_sku_share` — no earlier period to compare with

---
事实来源：`facts.json`（0f8edc756ca3）；明细见 HTML 报告与 `appendix.xlsx`。
