# QA flags

9 checks: 1 block, 6 warn, 2 info.

| level | id | action | impact | what |
|---|---|---|---|---|
| WARN | `trap.encrypted_file` | note | files=1, password_persisted=false | 1 file(s) are password-protected; the password was supplied at run time and is not stored |
| WARN | `trap.header_offset` | note | files=2 | 2 file(s) do not start with the column names; the header was located by matching known column names in the first rows |
| WARN | `trap.dup_day_across_files` | drop | rows=35, rows_dropped=35, row_share=0.0185, orders=35 | 1 calendar day(s) appear in more than one file; 35 identical row(s) were dropped from the earlier export |
| WARN | `trap.numeric_with_text` | note | cells=19, files=2, cells_repaired=19, cells_ignored=0 | 19 amount cell(s) carried a parenthetical note; the note was stripped and the number kept |
| INFO | `trap.deleted_status_prefix` | drop | rows=206, row_share=0.111, orders=204, zero_amount_rows=105 | 206 row(s) carry a deletion marker in the status column; they are excluded from GMV (105 of them also have a zero amount) |
| INFO | `trap.multi_sku_amount_dup` | note | rows=46, orders=22, overstatement=11,226.44, gmv_if_summed_by_row=21,384.28 | 22 order(s) span several rows and repeat the order amount on each row; summing rows instead of orders would overstate GMV by 11226.44 |
| BLOCK | `privacy.pii_column` | drop | columns=8, by_reason=1, names=4 | 8 column(s) hold personal data and were dropped before parsing; none of their values appear in any output |
| WARN | `trap.aftersales_right_censor` | note | estimated=true, horizon_days=15, periods=2 | after-sales exports stop before the sales window does; return metrics for late-window orders are right-censored |
| WARN | `trap.comparability` | note | sub_checks=4 (differ: window_days, promo_days, holiday_days) | the two windows differ in ways that move the numbers; see sub-checks |

## Column quality (worst first)

- `sales.finished_at` — filled 91.0% (963/1058), 951 distinct — blank_rows:95
- `sales.list_price` — filled 99.6% (1054/1058), 8 distinct — blank_rows:4
- `aftersales.picked_at` — filled 58.0% (47/81), 47 distinct — blank_rows:34
- `aftersales.merchant_received_at` — filled 66.7% (54/81), 54 distinct — blank_rows:27

Full table in appendix.xlsx (sheet `Columns`).

## Invariants

- `inv.1.daily_gmv.P1` — ok — sum(daily.gmv)=126587.6 vs gmv=126587.6
- `inv.2.segment_gmv.P1` — ok — sum(segment.gmv)=126587.6 vs gmv=126587.6
- `inv.3.price_band_gmv.P1` — ok — sum(price_band.gmv)=126587.6 vs gmv=126587.6
- `inv.4.variant_gmv.P1` — ok — sum(variant.gmv)=126587.6 vs gmv=126587.6
- `inv.6.valid_orders.P1` — ok — valid_orders=553 <= orders=583
- `inv.1.daily_gmv.P2` — ok — sum(daily.gmv)=212021.86 vs gmv=212021.86
- `inv.2.segment_gmv.P2` — ok — sum(segment.gmv)=212021.86 vs gmv=212021.86
- `inv.3.price_band_gmv.P2` — ok — sum(price_band.gmv)=212021.86 vs gmv=212021.86
- `inv.4.variant_gmv.P2` — ok — sum(variant.gmv)=212021.86 vs gmv=212021.86
- `inv.6.valid_orders.P2` — ok — valid_orders=998 <= orders=1045
- `inv.5.line_allocation` — ok — 1628 order(s) reconcile exactly
- `inv.7.no_nan` — ok — no NaN or Infinity in facts
