# A complete bundle, for reading

This directory is the output of

```bash
jdreport analyze \
  --sales tests/fixtures/sales_2026-09-24_2026-10-24.xlsx \
  --sales tests/fixtures/sales_2026-10-24_2026-11-23.xlsx \
  --aftersales tests/fixtures/aftersales_2026-09-24_2026-10-24.xlsx \
  --aftersales tests/fixtures/aftersales_2026-10-24_2026-11-13.xlsx \
  --traffic tests/fixtures/traffic_2026-10-24_2026-11-23.csv \
  --period P1=2026-09-24:2026-10-23 --period P2=2026-10-24:2026-11-23 \
  --locale all --out out/example
```

The fixture is synthetic (two fictional brands, fake names/addresses/phones), so this
is safe to read and to quote in issues.

| File | What it is |
| --- | --- |
| `facts.json` | every number the run produced — the only file a report reads |
| `manifest.json` | provenance: input files + sha256, mapping, checks with the user's decision, invariants, `facts_hash` |
| `qa_flags.md` | the data-check results as a markdown table |
| `brief.md` | one-page markdown summary |
| `appendix.xlsx` | the tables from `facts.json`, one sheet per dimension |
| `report.zh-CN.html` / `report.en-US.html` | the 10-chapter report, one per language |
| `charts/*.png` | the 15 charts the reports embed |

`run.log` is not committed here: it records wall-clock seconds, which would make the
directory change on every run and hide real differences in review.

Read `facts.json` as the interface: `docs/SCHEMA.md` documents every key in it. If a
key is missing, the report shows `—` and `facts.nulls` says why — never `0`.
