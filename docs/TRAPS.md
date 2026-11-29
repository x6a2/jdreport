# TRAPS

Eight data traps that appear in real 京东 exports, plus two adjacent hazards. Each
trap has a **rule id** (used by `checks/rules/*`, by `qa_flags.md`, and by the
mutation tests) and a **fixture instance** so the behaviour is reproducible without
real data.

| # | Rule id | Level | Fixture instance |
| --- | --- | --- | --- |
| 1 | `trap.dup_day_across_files` | warn | `sales_2026-09-24_2026-10-24.xlsx` and `sales_2026-10-24_2026-11-23.xlsx` both contain **2026-10-24**; the rows are identical |
| 2 | `trap.multi_sku_amount_dup` | info | ~1.2% of orders (≥6 per period) appear as 2–3 rows sharing one `订单金额` |
| 3 | `trap.numeric_with_text` | warn | ~1% of orders have `订单金额` = `"412.00（系统计算中，该值仅供参考）"` |
| 4 | `trap.deleted_status_prefix` | info | ~10% of rows have `订单状态` = `(删除)完成` etc.; half of those carry `订单金额 = 0` |
| 5 | `trap.header_offset` | warn | `aftersales_*.xlsx` row 1 is a merged banner; the real header is row 2 |
| 6 | `trap.aftersales_right_censor` | warn (always fires) | P1 cut off 1 day after sales end, P2 cut off **10 days** before sales end |
| 7 | `trap.encrypted_file` | block | `sales_2026-09-24_2026-10-24.xlsx` is an OLE/ECMA-376-encrypted file |
| 8 | `trap.comparability` | warn | P1 30 d vs P2 31 d; P1 has 7 国庆 holiday days, P2 has 21 promo days |
| 9 | `privacy.pii_column` | block | 4 PII columns present in every sales file (name, address, phone, virtual-number expiry) |
| 10 | `privacy.bundle_scan` | block | second-pass bundle scan (post-write, aborts the run) |

---

## 1 · `trap.dup_day_across_files` — the expensive one

**Symptom.** The store exports "last 30 days" and "this month"; both files contain the
boundary day. Concatenating double-counts it. In real data this silently inflated order
counts by ~4%.

**Detection.** Same slot, ≥2 files, date ranges intersect, and for a shared day the row
counts per file are within 0.8–1.2× of each other. (Per-day row counts, not totals —
totals hide it.)

**Action.** Keep the day from the file whose range *starts later* (the newer export),
drop those rows from the earlier file. Record both the day and the dropped row count in
the QA impact so the user can see exactly what was removed.

**Fixture.** Shared day `2026-10-24`; the P1 file gets a verbatim copy of the P2 rows.

## 2 · `trap.multi_sku_amount_dup` — order amount repeated per line

**Symptom.** A multi-item order is one row per item, each repeating the *order-level*
`订单金额`. Summing rows (instead of deduping) multiplies revenue.

**Detection.** Same `order_id` appears on >1 row and the `订单金额` values agree.

**Action.** Keep one order; allocate `订单金额` across lines with list-price weights
(D-00 §3.3) so line-level aggregates still sum to the order.

**Fixture.** At least six multi-line orders per period, including a 3-line order, an
equal-price/different-quantity pair, and a high+low basket — so weight maths cannot be
right by accident.

## 3 · `trap.numeric_with_text`

**Symptom.** `"412.00（系统计算中，该值仅供参考）"` in a money column. `to_numeric`
returns NaN and the order silently vanishes from revenue.

**Detection.** Value matches `[\d.]+\s*[（(].*?[）)]` while its numeric prefix parses.

**Action.** Strip the bracketed note, retry, keep the number, flag the row.

**Fixture.** ~1% of orders, whole order (all of its rows), so dedupe order does not
change the outcome.

## 4 · `trap.deleted_status_prefix`

**Symptom.** `(删除)完成` — a status prefix, not a status. It is *not* a cancelled order
and its amount is often zeroed out. Treating it as 完成 adds phantom GMV; treating the
whole row as cancelled deletes real orders.

**Detection.** Status starts with `(删除)` or `（删除）`.

**Action.** Set `is_deleted = true`; exclude from GMV; if the amount is 0 on top of
that, also set `zero_amount = true` (a different signal: a deleted order whose amount
was zeroed looks like a data-loss row, not a normal deletion).

**Fixture.** ~10% of rows, and exactly half of the deleted orders have `订单金额 = 0`.

## 5 · `trap.header_offset`

**Symptom.** The after-sales export writes a merged banner ("导出时间 …") in row 1;
row 2 is the header. `read_excel` with defaults yields columns `Unnamed: 0…`.

**Detection.** Probe the first 5 rows; the row that matches the most known semantic
columns wins. Blank column names become `unnamed_<i>` rather than being dropped.

**Action.** Re-read with that header row; record `header_row` in the manifest.

**Fixture.** After-sales files only — so the sales reader must *not* be hardcoded to
row 1 either.

## 6 · `trap.aftersales_right_censor`

**Symptom.** The after-sales export stops before the sales window does, so late
returns are missing. Reported naively, return rates look like they fell.

**Detection.** `max(售后申请时间) + 15 days > sales window end` ⇒ the export is
right-censored. Second signal: the share of recent sales rows still in
等待出库/待收货 (the sale may not even have shipped yet).

**Action.** Mark after-sales metrics `estimated = true`, attach the standard disclaimer
paragraph, and show the sales-side proxy next to the return rate.

**Fixture.** P1 gap ≈ 1 day, P2 gap = 10 days — one period short, one period long, so
the flag cannot be hardcoded.

## 7 · `trap.encrypted_file`

**Symptom.** The file is a 10 KB OLE container (`d0cf11e0`), not a zip; Excel only opens
it after a password prompt.

**Detection.** Magic bytes `d0cf11e0` **and** an `EncryptedPackage` stream
(msoffcrypto `is_encrypted()`).

**Action.** Blocking check: stop, ask for the password in the UI/CLI, decrypt in memory.
The password is never written to disk, the manifest, or logs; a wrong password surfaces
as a normal error with no hint about the content.

**Fixture.** P1 sales file, password shared only between `tools/make_fixture.py` and the
tests (D-12).

## 8 · `trap.comparability`

**Symptom.** Two periods "comparable" by label, not by content: different lengths,
different promo exposure, holidays in one and not the other, different weekday mix.

**Detection.** Report as sub-items, each independently assessable:
(a) `promo_days` differ; (b) holiday days inside the window; (c) window length;
(d) weekday composition.

**Action.** Warn; every delta in the report carries the caveat, and the comparability
block is rendered before any "growth" sentence.

**Fixture.** All four sub-items fire: 30 vs 31 days, 0 vs 21 promo days, 7 vs 0 holiday
days, and a shifted weekday mix (P2 starts on a Saturday).

---

## Adjacent hazards

**9 · `privacy.pii_column`** — column *name* or content matches phone / ID-card /
address patterns ⇒ drop the whole column before anything is written. The fixture keeps
plausible-looking fake PII so the drop is observable (and so a regression that keeps the
columns fails loudly).

**10 · `privacy.bundle_scan`** — after the bundle is written, scan every text file and
the `facts.json` strings again; a hit deletes the files that run just wrote and raises
`PrivacyViolation`, so the only thing left on disk is never the unsafe artifact.
(Verified by `tests/test_regression.py::test_bundle_contains_no_pii` on a clean run; the
failing path is exercised by pointing the scanner at a doctored bundle.)

The digit-run patterns are anchored (`(?<!\d)…(?!\d)`). An unanchored phone pattern
also matches a fragment of a sha256, which blocked a clean bundle once in 17 runs —
a false alarm on a gate whose whole value is that it never cries wolf. See D-37.

---

## Mutation switches

`--disable <rule-id>` switches **one finding** off. It does not switch the *handling*
off: the pipeline drops the overlap day, the deleted rows and the PII columns before
any check runs, so the numbers must be identical with and without the finding
(D-24 in [DECISIONS.md](DECISIONS.md)). This is the contract the mutation tests
enforce — a check that changed the numbers would mean the pipeline had started
repairing things silently.

| Toggle | Observed change |
| --- | --- |
| `--disable trap.dup_day_across_files` | the `drop` finding disappears; P1 GMV, orders and SKU shares unchanged |
| `--disable trap.multi_sku_amount_dup` | the `note` finding disappears; GMV unchanged (it was never summed by row) |
| `--disable trap.numeric_with_text` | the finding disappears; the repaired numbers stay (cleaning, not checking) |
| `--disable trap.deleted_status_prefix` | the finding disappears; deleted rows stay excluded |
| `--disable trap.header_offset` | the finding disappears; the header is still located by matching column names |
| `--disable trap.encrypted_file` | the finding disappears; the file is still decrypted |
| `--disable trap.aftersales_right_censor` | the finding disappears, but `facts.aftersales.*.estimated` stays `true` |
| `--disable trap.comparability` | the comparability finding disappears; both periods still report their own promo/holiday days |
| `--disable privacy.pii_column` | the finding disappears; the columns were still dropped |
| `--disable aftersales.orphan_services` | not exercised by the fixture (no orphans); the rule is covered by `tests/test_checks.py` |
| `--disable aftersales.duplicate_services` | not exercised by the fixture (no duplicate ids); same coverage note |

Regression on the other side: if the *handling* were removed (dedup, deleted-row drop,
cent allocation), the invariant tests fail — that is what `tests/test_invariants.py`
re-derives from the published facts independently of `metrics/invariants.py`.
