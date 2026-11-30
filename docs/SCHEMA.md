# SCHEMA

`schema_version = "1.0"`. Both `facts.json` and `manifest.json` carry it; a reader that
does not recognise the version must refuse the bundle rather than guess (D-05).

This document describes what the code *emits*, not what it hopes to emit. The reference
instance is `tests/fixtures/expected_facts.json`, produced by
`tools/make_golden.py` and compared number-by-number in `tests/test_regression.py`.

Conventions (from D-00):

| Kind | Representation |
| --- | --- |
| money | yuan, `float`, 2 decimals; never a string |
| ratio | `float` 0–1 (display converts to 1-decimal percent) |
| count | `int` |
| date | `"YYYY-MM-DD"` (periods, days, holidays) |
| timestamp | `"YYYY-MM-DDTHH:MM:SS"` local time, no offset |
| missing | `null`, **always** accompanied by an entry in `nulls[]` |
| NaN / ±Inf | forbidden — converted to `null` before serialisation (invariant 7) |
| id | `str`; never a number (17-digit order ids do not survive a float) |

A rate is always accompanied by `"<rate>_denominator"`: a human-readable description of
the base, not a number. Example: `"cancel_rate_denominator": "orders (including
cancelled)"`. A reader must never infer the denominator from the metric name.

## When this version changes

`schema_version` tracks the **shape** of `facts.json` / `manifest.json`, not the tool
(D-40). Three rules, in order of who breaks:

| Change | `schema_version` | What a reader must do |
| --- | --- | --- |
| A key is added | unchanged (additive) | ignore what it does not know |
| A key is renamed or removed, or its type changes | **bumped** | refuse the bundle, do not guess |
| Only numbers/definitions change (same keys) | unchanged | re-read the same keys; the meaning may have moved, so compare `tool_version` |

Consequences for this repository:

- every `facts.json` and `manifest.json` carries both `tool_version` and
  `schema_version`; a bundle is only reproducible against the pair that wrote it;
- because `tool_version` sits inside `facts.meta`, a version bump requires
  regenerating `tests/fixtures/expected_facts.json` and `examples/bundle/` — the golden
  pins the bytes, the version string is one of them;
- `platforms/jd.yaml` has its own `schema_version` for the *profile file*; the two move
  independently (a profile may be extended without touching the facts contract).

---

## facts.json

Top level, in emission order:

| Key | Type | Meaning |
| --- | --- | --- |
| `schema_version` | str | `"1.0"` |
| `meta` | obj | `tool`, `tool_version`, `profile_id`, `locale`, `dimension_order[]`, `row_counts{sales, orders, aftersales}` |
| `periods` | list | `{id, label, start, end, days, promo_days, holiday_days}` per period |
| `deltas` | obj | `{gmv, gmv_daily, orders, aov, units, asp, as_rate}` → `{value, pct}`, plus `decomposition` and `mix` |
| `metrics` | obj | keyed by period id → `{sales, structure}` |
| `dimensions` | obj | keyed by period id → `{variant, brand, price_band, sku}` |
| `series` | obj | keyed by period id → `{daily, hourly, weekday, order_value_hist, cv, peak_day}` |
| `segments` | obj | keyed by period id → promo-phase rows (plus `baseline`) |
| `columns` | obj | keyed by period id → `{sales[], aftersales[]}` column quality (see below) |
| `retention` | obj | one object for the whole run (needs two periods) |
| `aftersales` | obj | keyed by period id |
| `nulls` | list | `{path, reason}` for every `null` above |
| `checks` | list | QA findings (same objects as in `manifest.json`) |
| `invariants` | list | `{id, ok, detail, impact}` — the seven invariant families |

### `metrics.<period>.sales`

`gmv`, `gmv_daily`, `gmv_denominator_days`, `orders`, `orders_daily`, `units`, `aov`,
`aov_denominator`, `asp`, `asp_denominator`, `recv`, `valid_orders`, `valid_gmv`,
`cancel_rate`, `cancel_rate_denominator`, `valid_order_rate`, `discount_rate`,
`discount_rate_denominator`, `buyers`, `repeat_rate`, `repeat_rate_denominator`, `arpo`,
`arpo_denominator`, `promo_days`.

`orders` counts every order in the window after deleted rows are dropped, including
cancelled ones; `valid_orders` additionally requires a positive amount (D-20).
`gmv` is the sum of **order** amounts, not of per-line amounts and not of 实付金额.

### `metrics.<period>.structure`

`sku_count`, `variant_count`, `top1pct_gmv`, `top10pct_gmv`, `top10_sku_gmv`,
`top1pct_sku_count`, `sku_gmv_concentration` (a description string), `new_skus[]`,
`new_sku_gmv`, `new_sku_gmv_share`, `new_sku_reference`, `churned_skus[]`,
`churned_sku_gmv`, `churned_sku_share`, `churned_sku_reference`.

For the first period there is no earlier period to compare with, so the four
`new_sku*` / `churned_sku*` values are `null` with the reason "no earlier period to
compare with", and the lists are `[]`. `top10_sku_gmv` is an **amount**, which equals the
period GMV whenever the store has ten SKUs or fewer.

### `dimensions.<period>.<dimension>[]`

`{key, label, gmv, gmv_share, units, skus, orders, aov}`, sorted by `gmv` descending.
`dimensions.<period>.sku[]` additionally carries `variant` and `brand`.
`gmv_share` is over the dimension total and sums to 1 (invariants 2–4). `label` is
locale-dependent (`price_band` uses `"250–300 元"`); `key` never is.

### `deltas.decomposition`

`{gmv_pct, volume_pct, price_pct, interaction_pct, method}` — GMV growth split into
order-count and AOV effects with the interaction term kept separate, so the three parts
add up to `gmv_pct` exactly (`gmv = orders × aov`, `method` names that identity). Rendered
in the report's cover sentence; the numbers are identical in both languages.


### `columns.<period>.{sales,aftersales}[]`

One row per **mapped** field, in the profile's field order, describing what the metrics
actually saw after cleaning (not what the file claimed):

| Field | Type | Meaning |
| --- | --- | --- |
| `field` | str | canonical field name, e.g. `list_price` |
| `filled` / `total` | int | rows with a usable value / rows in the frame |
| `share` | float\|null | `filled / total`, or `null` when the frame is empty |
| `distinct` | int | distinct non-null values |
| `top` | list | `{value, count}`, up to 5, **only** for low-cardinality fields; always `[]` for identifiers (`order_id`, `sku_id`, `buyer_hash`, …) |
| `notes` | list | `blank_rows:N`, `single_value`, `high_cardinality` |

It exists so a reader can see that `list_price` is 0.4 % blank or that a status column has
one value, without opening the export. The report's appendix prints the eight worst fields
per slot (empty first, single-valued next) and `qa_flags.md` lists the same set; the
complete table is the `Columns` sheet of `appendix.xlsx`.

### `checks[]` — traps and assertions

Each finding is `{id, level, action, message, impact, details, confirmed_by_user, confirmed_at}`.
Two families share the list, distinguished by id:

* `trap.*` / `privacy.*` / `aftersales.*` — the built-in rules, which know how to repair
  what they find. `impact` carries the numbers the repair moved (`rows_dropped`,
  `gmv_if_untreated`, …).
* `assert.*` — rules declared in `platforms/jd.yaml` under `assertions:`, one finding per
  failing assertion, carrying `details.samples[]` (up to five `{order_id, value}` rows).
  The pipeline cannot repair these; it reports them so a reader sees the rows, not just a
  count. Buyer columns are never sampled, and `--disable assert.<id>` turns off exactly
  one assertion.

### `deltas.mix[]`

`{field, value, previous_share, current_share, delta_pp}` — the composition of `status`,
`source`, `invoice_type`, `price_band`, `brand` and `expectation`, where it moved by at
least 2 percentage points between the last two periods, biggest move first. A mirrored
pair (`completed +2.3pp` and `cancelled −2.3pp`) is reported once, as the gain. It says the
mix moved; it never claims why.

### `dimensions.<period>.sku[]`

Same shape as the other dimensions, plus `sku_id`-level extras carried from the first
line of each SKU: `variant`, `brand`. Sorted by `gmv` descending; the report's SKU table
prints the first 20. `label` is `商品名称`, so it is data, not a locale string.

### `series.<period>`

- `daily[]`: `{date, gmv, orders, units, aov, promo}` — one row per calendar day of the
  window, zero-GMV days included (a missing day is a gap, not a zero). `aov` is `null`
  on days without orders, never `0`.
- `order_value_hist[]`: `{label, low, high, orders, gmv, share, gmv_share}` — the order
  count by order-value bucket (`<50`, `50-100`, …, `600+`, edges from
  `metrics/core.py:VALUE_BINS`). `share` is over orders, `gmv_share` over GMV; both are
  shares of the same period, so `sum(share) == 1`.
- `hourly[]`: `{hour, gmv, orders}` — 24 rows, keyed on `下单时间`.
- `weekday[]`: `{weekday, label, gmv, orders, days}` — `days` is how many of that weekday
  the window contains, so per-weekday averages are honest.
- `cv`: coefficient of variation of daily GMV (sample std, ddof=1, divided by mean).
- `peak_day`: `{date, gmv, orders}` for the single highest-GMV day.

### `segments.<period>[]`

`{id, label, start, end, days, gmv, gmv_daily, orders, units, aov}`. Phases come from
`promo_calendar` clipped to the window, plus a `baseline` segment for the leftover days,
so `sum(days) == period.days` exactly and `sum(gmv) == period gmv` (invariant 2).

### `retention` (global, not per period)

`cross_period_return_rate`, `cross_period_return_rate_denominator`, `previous_buyers`,
`current_buyers`, `returning_buyers`, `new_buyers`, `new_buyer_share`,
`new_buyer_share_denominator`, `old_buyer_gmv`, `new_buyer_gmv`, `old_buyer_gmv_share`,
`old_buyer_gmv_share_denominator`, `old_aov`, `new_aov`, `aov_gap`.

"Old" means a buyer who also bought in the previous period; that is why this object is
not keyed by period. A one-period run emits `retention: {"_reason": "needs two periods
to compare buyers across periods"}` instead of empty numbers, so the report can say why
the section is blank.

### `aftersales.<period>`

`estimated`, `estimated_reason`, `as_orders`, `as_services`, `as_rate(+_denominator)`,
`physical_return_units`, `physical_return_rate(+_denominator)`, `refund_amt`,
`refund_rate(+_denominator)`, `refund_per_order(+_denominator)`,
`as_cancel_rate(+_denominator)`, `auto_audit_rate(+_denominator)`,

`flash_refund_share(+_denominator)`, `lag_days[]` (`{bin, low_days, high_days, services,
share}`), `lag_median_days`, `lag_3d_share(+_denominator)`, `lag_3d_threshold_days`,
`reason_share[]` (full counts over every reason observed — never a top-N slice),
`variant_aft_rate[]` (`{variant, orders, as_orders, as_rate}`).

`estimated: true` whenever the after-sales export stops more than `censor_horizon_days`
(15) before the sales window ends. Both fixture periods are estimated, by design
(D-15); the report prints a caveat instead of pretending the last days are comparable.

---

## Reproducibility

Nothing in `facts.json`, `manifest.json` or the HTML report records the wall clock, so two
runs over the same files are **byte-identical** (the zip differs only in `run.log`, which
carries the elapsed seconds). A diff between two bundles therefore shows only what actually
changed. When you do need to record when a bundle was built, pass `--stamp`: it adds
`manifest.generated_at` and the report footer reads it; everything else stays the same.

## manifest.json

| Key | Type | Meaning |
| --- | --- | --- |
| `schema_version` | str | `"1.0"` |
| `tool_version` | str | package version that produced the bundle |
| `locale` | str | `zh-CN` / `en-US` |
| `periods` | list | `{id, label, start, end, days}` |
| `sources` | list | one per input file (see below) |
| `mapping` | obj | `profile_id`, `profile_path`, `dropped_pii_columns[]`, `overrides{file: {field: column}}` (manual fixes made on screen 2; empty for CLI runs) |
| `checks` | list | `{id, level, action, message, impact, details?, confirmed_by_user, confirmed_at}` |
| `check_summary` | obj | `{info, warn, block}` counts |
| `invariants` | list | `{id, ok, detail, impact}` |
| `dimensions` | list | dimension ids in order (`["variant", "brand", "price_band"]`) |
| `facts_hash` | str | sha256 of the canonical `facts.json` |
| `bundle_hash` | str | sha256 of `facts.json` bytes + canonical manifest without this key |

`sources[]` = `{slot, filename, sha256, bytes, rows, sheets[], header_row, encrypted,
encoding, columns}`. `header_row` is the 1-based row the header was found on (trap 5
shows `2` for the after-sales files). `encrypted` is `true` for the OLE file; the
password is never recorded, only `impact.password_persisted: false` on the finding.

`facts_hash` is the reproducibility handle: same inputs + same profile ⇒ same hash. The
determinism test asserts two runs produce byte-identical `facts.json`.
