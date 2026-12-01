# jdreport

![CI](https://github.com/x6a2/jdreport/actions/workflows/ci.yml/badge.svg)

Local, offline-first analytics for JD.com (京东) store exports. Point it at the
files you already downloaded from 商家后台 — 订单明细, 售后明细, 流量日报 — and it
gives you a reproducible **facts bundle** (`bundle/`) plus a fact-only HTML report.

- **No network, no cloud, no upload.** Everything runs on your machine.
- **No PII in the output.** Customer name / address / phone columns are dropped on
  read; the bundle is scanned again before it is written.
- **Facts are separated from opinions.** `facts.json` holds numbers only; the report
  renders those numbers and marks every judgement sentence so you can see what is
  measured and what is inferred.
- **Reproducible.** Same inputs + same profile ⇒ same `facts_hash`. The test fixture
  ships in this repo and regenerates byte-for-byte.

## Status

| Stage | State |
| --- | --- |
| Skeleton, platform profile, fixture generator | done |
| ingest → mapping → clean → checks → metrics (CLI, `facts.json`) | done (M1) |
| bundle writer (`facts.json`, `manifest.json`, `qa_flags.md`, `run.log`) | done (M1) |
| charts, bilingual HTML report, brief, appendix, zip | done (M2) |
| Local UI (127.0.0.1 only) | done (M3) |
| `doctor`, bundled font, portable zip, CI | done (M4) |

M1 is a headless milestone: the CLI produces a facts bundle and the seven invariants
hold on the fixture. M2 adds the reader-facing artifacts — 15 charts, one HTML report per
language, a markdown brief, an Excel appendix and the zip that carries them — all
rendered from `facts.json` alone, so the report cannot disagree with the numbers. The
report states facts only: chapters 08 and 10 are `data-judge` slots left empty on
purpose (D-26). M3 adds the local UI: five screens over the same pipeline, no network, no build step.

## The local UI

```bash
.venv/Scripts/jdreport serve --port 8765
```

It prints `数据不会离开这台电脑 · data never leaves this machine` and binds
`127.0.0.1` only — a non-loopback host is refused even if you ask for one, and every
request must carry a loopback `Host` header (DNS rebinding is not a hole here). The
five screens walk the same pipeline the CLI runs:

1. **选择文件** — drop the exports into their slots, see what the server thinks each
   file is (format, encoding, encrypted or not), the inferred period windows and the
   day that two files have in common. Password prompts are per session and in memory.
2. **字段映射** — every field with the column it matched, how confident the match is,
   and the header row used; PII columns are marked red and dropped; a 20-row preview
   shows the derived 机型 / 品牌 before you trust the mapping.
3. **数据体检** — the nine findings with their level and the *measured* impact
   ("不处理会多算 GMV 21,034.51 元"). Two repairs are yours to keep or reject, and a
   `block` finding (PII) must be confirmed before the run button unlocks.
4. **运行** — the pipeline narrates its phases; cancel stops at the next phase boundary.
5. **结果** — the report in a same-origin frame with a table of contents, the download
   bar, and a privacy note that says what was dropped.

The whole interface is bilingual: the header carries **语言 / Language:**, and switching
it re-renders the page (and writes the report) in that language — the dictionary covers
every label, hint, impact line and error the page can show. "Also write the Chinese
report" keeps a second report file when you want both (D-41).

The UI is `http.server` + Jinja2, not NiceGUI (D-34): four fewer libraries to freeze for
the portable build, and a server small enough to read before running it.

## Look before you run

```bash
jdreport peek export.xlsx                 # sheet, header row, columns, fill rates
jdreport peek export.xlsx --slot aftersales --header-row 2
jdreport peek some-folder --json          # every file in it, machine-readable
```

`peek` is the answer to "why did it say there is no header": it prints which sheet was
read, which row it took as the header (with the per-row match scores), which columns were
mapped to which fields, how full each column is, and the first rows as the pipeline sees
them. It is read-only and never writes anything; encrypted files take `--password-env`.

`jdreport analyze` also runs the assertions declared in `platforms/jd.yaml` (negative
amounts, quantities outside 1–999, `京东价` more than 5 % empty, status words nobody has
seen, duplicate service ids). A failure names the offending rows, not just a count.

Two runs over the same files produce identical bytes (the zip differs only in `run.log`),
so `diff` between two bundles shows only what changed. Add `--stamp` when you need the
build time written down.

The same numbers appear in every run, whether you look or not: the report appendix prints
the eight worst fields per slot (`columns.<period>` in `facts.json`), `qa_flags.md` lists
them, `appendix.xlsx` has the full table on the `Columns` sheet, and `deltas.mix` says
which status/source/price-band shares moved by more than two points.

## Check the machine

```bash
jdreport doctor          # 中文, one line per check
jdreport doctor --json   # same facts, for the portable build and CI
```

Twelve checks: Python version, dependencies, the platform profile, the chart font,
whether `127.0.0.1:8765` is free, whether the temp directory is writable, whether the
current path is short enough for Windows, console encoding, and the timezone data the
promo calendar needs. Exit code 1 only when something **fails**; a missing Chinese
font is a warning that says the charts will show boxes.

## Download (no Python needed)

Get the zip from the [latest release](https://github.com/x6a2/jdreport/releases/latest),
unpack it anywhere **except** `C:\Program Files`, and double-click `启动.bat`. It carries
its own CPython 3.12, opens the UI on `127.0.0.1`, and never talks to the network.

Builds from source:

```bash
python tools/build_portable.py          # dist/jdreport-portable-win64/ + .zip
```

The zip unpacks to a folder with `启动.bat` (opens the UI), `命令行.bat` (CLI) and a
real CPython 3.12 inside it. Nothing to install, ~70 MB compressed. The script *runs*
the result — `version`, `doctor --json`, and an analyze against the fixture — before it
writes the archive (D-39). The archive is attached to a release, never committed: it is
70 MB, and GitHub refuses files over 100 MB anyway.

## Quickstart on the fixture

The fixture needs a password (it is test data; the password lives only in the tests):

```bash
export JDREPORT_PASSWORD=fixture-pass-2026      # Windows: set JDREPORT_PASSWORD=...
.venv/Scripts/jdreport analyze \
  --sales tests/fixtures/sales_2026-09-24_2026-10-24.xlsx \
  --sales tests/fixtures/sales_2026-10-24_2026-11-23.xlsx \
  --aftersales tests/fixtures/aftersales_2026-09-24_2026-10-24.xlsx \
  --aftersales tests/fixtures/aftersales_2026-10-24_2026-11-13.xlsx \
  --traffic tests/fixtures/traffic_2026-10-24_2026-11-23.csv \
  --period "P1=2026-09-24:2026-10-23" --period "P2=2026-10-24:2026-11-23" \
  --locale all \
  --out out/m1
```

Output: one line per period, the QA tally, the invariant tally, `charts 15`, the report
names, then `out/m1/` with

| file | what it is |
| --- | --- |
| `facts.json` | numbers only, every metric with its denominator |
| `manifest.json` | sources, header rows, hashes, mapping, checks, invariants |
| `qa_flags.md` | the traps that fired, with impact counts |
| `brief.md` | one-page markdown summary of the same numbers |
| `appendix.xlsx` | every table in the report as sheets, deterministic |
| `report.zh-CN.html` / `report.en-US.html` | the report, self-contained but for `charts/` |
| `charts/*.png` | 15 charts, P1 grey / P2 blue |
| `run.log` | what ran, in what order, how long |

and `out/m1.zip` holding all of it. Open the HTML in a browser; it needs no server.
`--locale zh-CN` (default) or `--locale en-US` writes one report, `--locale all` both;
`--no-report` skips charts, reports, brief, appendix and zip when only the facts are
wanted.

Exit codes: `0` ok · `1` a failed invariant or a `reject`-level finding · `2` unusable
input. `--disable <check-id>` switches one check off (the mutation tests use this);
`--dry-run` computes the facts without writing a bundle.

## Tests

```bash
.venv/Scripts/python -m pytest -q
python tools/make_golden.py          # rewrite tests/fixtures/expected_facts.json
python tools/make_golden.py --check  # fail if the committed golden is stale
```

The golden file is generated, never hand-edited. Regression compares every number to
1e-6 relative; invariants re-derive the sums from the published facts; mutation tests
switch each check off in turn and assert the numbers do not move.

## Pipeline

```
raw exports ──ingest──> tables ──mapping──> canonical columns ──clean──> normalised
   ──checks──> qa flags ──metrics──> facts.json ──bundle/render──> brief + report
```

Module boundaries are one-way (HANDOFF §5.1). `metrics` produces data only; nothing
downstream of it is allowed to compute a metric.

## Install & run

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"     # Windows; use bin/python on POSIX
.venv/Scripts/python -m jdreport version
.venv/Scripts/python -m jdreport analyze --help
```

## Test fixture

`tests/fixtures/` contains a synthetic universe (two fictional brands, `Lumen` and
`Halcyon`; ~1.7k orders; all names, addresses and phone numbers are obviously fake)
that deliberately contains the eight data traps documented in
[docs/TRAPS.md](docs/TRAPS.md).

```bash
python tools/make_fixture.py            # regenerate (deterministic, --seed fixed)
python tools/make_fixture.py --verify-only
```

Regeneration is deterministic: same seed ⇒ same bytes ⇒ same sha256 in
`tests/fixtures/fixture_manifest.json`. If a dependency changes the bytes, the
manifest test fails on purpose so the change is reviewed, not silently absorbed.

## Layout

```
src/jdreport/       pipeline packages (ingest, mapping, clean, checks, metrics, bundle, render, ui)
src/jdreport/platforms/jd.yaml   JD export profile: column aliases, status vocab, promo calendar
tools/              fixture + golden generators
docs/               DECISIONS / TRAPS / SCHEMA
tests/              fixture universe + regression, mutation and invariant tests
```

## Privacy

This repository contains **no real store data**. `data/`, `out/`, `profiles/` and
`bundle/` are gitignored; the fixture is generated from a fixed seed and uses
fictional brands. The encrypted fixture file uses a password that lives only in the
test code, and the password is never written to disk or to logs.

The only place real brand names appear is the denylist in `tools/make_fixture.py`, which
exists so the generator refuses to emit them; `privacy.no_real_brand` checks the
generated rows against it.

## License

Apache-2.0 — see [LICENSE](LICENSE).

The documentation under `docs/` and the report templates
(`src/jdreport/render/templates/`) are licensed CC BY-NC 4.0: you may read, share and
adapt them for non-commercial use with attribution. The bundled font subset is under
the SIL Open Font License 1.1 — see
[src/jdreport/assets/fonts/OFL.txt](src/jdreport/assets/fonts/OFL.txt).

中文说明见 [README.zh-CN.md](README.zh-CN.md)。
