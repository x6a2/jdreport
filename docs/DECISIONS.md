# DECISIONS

Design decisions for jdreport. Inherited constraints come from `../HANDOFF.md`
(the frozen design); entries below record what that document leaves open, plus
anything a reader of the code would otherwise have to guess.

Format: `D-nn` · status (`active` / `open question` / `superseded`). Numbers in
`tests/fixtures/expected.json` are *generated*; if a decision changes a number, the
golden file is regenerated, never hand-edited.

---

## Inherited (do not re-litigate)

**D-00 · 口径** — Money in yuan, 2 decimals. Ratios stored 0–1, displayed as 1
decimal percent. Missing data is `null` plus a `nulls[]` reason — never `0`. Order-level
metrics dedupe by `order_id`. GMV main basis is 订单金额 (order amount), not 应付金额
(payable). When two periods have different lengths, always report absolute value *and*
per-day average.

**D-01 · Five invariants over the business facts** — daily / segment / price-band /
variant sums must reconcile to GMV; per-order line GMV must reconcile to order amount
(±0.01); `valid_orders ≤ orders`; no NaN/Inf anywhere in `facts.json`.

**D-02 · Module boundaries** — `ingest → mapping → clean → checks → metrics → bundle → render`,
one-way. `metrics` emits numbers only, no prose. `render` must not compute.

**D-03 · Traps are first-class** — every trap in `docs/TRAPS.md` is detected, reported
as a QA check with level + action + impact, and can be individually disabled for
mutation tests.

**D-04 · PII never leaves the machine** — known PII columns are dropped at read time;
after the bundle is written it is scanned again and the run aborts on a hit.

**D-05 · schema_version is part of the contract** — it is written into both
`facts.json` and `manifest.json`; a reader that does not know the version must refuse
to render rather than guess.

---

## Local decisions (this repository)

**D-10 · Fixture encryption requires `msoffcrypto-tool >= 6.1`.** `ECMA376Agile.encrypt`
is the only supported path to an *encrypted* fixture; 6.0 and older can only decrypt.
Recorded as a hard lower bound in `pyproject.toml`.

**D-11 · Fixture encryption must be byte-deterministic.** Real ECMA-376 agile
encryption mixes random salts and the current time into the OLE container, so two runs
produce different bytes and the committed artifact would churn. `tools/make_fixture.py`
therefore patches, *for the duration of the encrypt call only*:

- `msoffcrypto.method.ecma376_agile.secrets.token_bytes` → seeded `random.Random`
  based generator (salt + verifier salts),
- `msoffcrypto.method.container.ecma376_encrypted.datetime2filetime` → constant
  FILETIME (the CFB directory "last modified"), because the writer calls
  `datetime2filetime(datetime.now())` at `ecma376_encrypted.py:386`.

Both patches are restored in a `finally` block. This is a *test-fixture* concern; the
pipeline never patches anything. If a future msoffcrypto release makes the call sites
unpatchable, the generator degrades to non-deterministic bytes and the manifest test
reports it instead of failing the build silently.

**D-12 · Fixture password lives in test code only.** `tools/make_fixture.py` and the
tests share one constant. It is never written into a fixture, a manifest, `run.log` or
an error message; `--verify-only` re-decrypts in memory only.

**D-13 · Two periods: P1 = 2026-09-24…10-23 (30 days), P2 = 2026-10-24…11-23 (31 days).**
Different lengths are deliberate (they exercise the "absolute + per-day" rule, D-00).
P1 contains 国庆 2026-10-01…10-07 (7 holiday days) and no promo; P2 contains a 21-day
Double-11 promo. Comparable-but-not-identical, which is exactly what the
comparability check must say out loud.

**D-14 · Promo calendar for P2 = 2026-10-24…11-13, exactly 21 days**: 预热 10-24…10-31
(8), 大促 11-01…11-10 (10), 峰值 11-11 (1), 返场 11-12…11-13 (2). P2's remaining 10
days (11-14…11-23) are baseline.

**D-15 · Aftersales export cutoffs are earlier than the sales window.** P1: sales end
10-23, aftersales export cut at **10-24 15:50**. P2: sales end 11-23, aftersales export
cut at **11-13 15:50** (10-day gap). Both periods therefore hit trap 4.6
(`aftersales_right_censor`) and every after-sales metric is `estimated = true` with the
standard disclaimer. The fixture also keeps recent orders in 等待出库/待收货 so the
"sales-side proxy" sub-signal has something to measure.

**D-16 · Price bands (filter category, configurable per category)** —
`<100`, `100–150`, `150–200`, `200–250`, `250–300`, `300+`; min inclusive, max
exclusive, evaluated on 京东价 (list price). A unit with a missing list price is
banded by its implied unit price (`line_gmv / qty`) and the banded-GMV invariant then
covers it too.

**D-17 · Variant is extracted from 商品名称, not from 商品ID.** `jd.yaml` holds the
regex `适配\s*([A-Za-z0-9 ]+?)\s*型` plus an alias map, so a title change cannot
silently fork a new variant. Brand is a dictionary lookup (`Lumen`, `Halcyon`) with a
first-token fallback.

**D-18 · Fixture IDs are text.** 17-digit order numbers exceed float precision; the
generator writes them as strings with an explicit `@` number format. Reading code must
therefore never let pandas infer them as numbers.

**D-19 · Extra edge cases beyond the eight traps** (cheap to keep, easy to forget):
GBK-encoded `traffic_P2.csv` (no BOM), 4 orders with a blank 京东价 in P2 (3 single-line,
1 two-line), and one after-sales file whose row 1 is a merged banner. These are *not*
counted as traps; they exist so cleaning code is forced to handle them.

**D-20 · `cancel_rate` denominator — RESOLVED.** `1 - valid_orders / orders` is only
meaningful if `orders` counts *all* orders, including cancelled ones. Final rule:
`orders` = every order in the window that survived the deleted-row drop (a deleted row
is not an order we ever sold); `valid_orders` = orders that are not cancelled **and**
carry a positive amount; `cancel_rate = 1 - valid_orders / orders`. Implemented in
`metrics/core.py:sales_metrics`, with `cancel_rate_denominator` and
`valid_order_rate` next to it so a report can state the base. Fixture check: P1
0.051458 (553/583), P2 0.044976 (998/1045) — a real ratio, not a rounding artefact.

**D-21 · Missing 京东价 on a multi-line order** (only one line blank). Chosen rule:
impute the implied unit price `order_amount / total_qty` for the blank line, then apply
the normal 牌价 weight formula. This keeps §3.3's assertion (`Σ line_gmv = order_amount`)
true without special-casing the order.

**D-22 · Line allocation is exact to the cent, not merely within tolerance.** §3.3 only
requires `Σ line_gmv = order_amount` within 0.01. The implementation rounds each line to
cents and then pushes the *whole* residual into the order's largest line
(`clean/normalize.py:_allocate_exact`). Reason: six price bands of 2-decimal numbers
otherwise drift a cent or two away from the period GMV, and an invariant that is
"almost" true teaches readers to ignore invariants. `assert_line_allocation` therefore
asserts exact equality and the pipeline aborts if it ever fails.

**D-23 · Deduplicate before allocating.** The overlap day (trap 1) appears in both sales
files. If allocation ran first, the duplicated rows would split the day's GMV between
two copies of the same order and every downstream SKU share would be wrong by half a
day. Order is fixed in `pipeline.analyze`: dedup → allocate → sort. Documented in the
module docstring because it is invisible in the numbers when it is right.

**D-24 · Checks report, the pipeline repairs.** Every finding names an `action`
(`note` / `drop` / `review` / `reject`) and the pipeline performs the `drop` *before*
the checks run, so a check is a statement about data that already changed. Consequence:
`--disable <id>` removes the finding but must not move a single number — enforced by
`tests/test_mutations.py::test_findings_do_not_change_the_numbers`.

**D-25 · A `block` finding does not stop the run in M1.** `privacy.pii_column` is
`block`/`drop`: the columns are removed and the bundle is written, because the drop made
the output safe — the fixture run exits 0 with that finding present. What fails a run is
a `reject` action (`CheckResult.blocks`) or the post-write `scan_bundle` gate
(`PrivacyViolation`), i.e. the case where data actually escaped. Level says how bad it
would be if ignored; action says what happens now. A future M4 `doctor` command can
choose to treat `block`/`drop` as fatal for unattended runs.

## M2 · The report

**D-26 · The report states facts; judgement lives in empty slots.** §7 splits sentences
into 事实句 (arithmetic on `facts.json`: sums, shares, rankings, deltas) and 判断句
(cause, trade-off, what to do). Only the first kind is generated. Chapters 08 and 10 are
emitted as `<section data-judge="ch08">` / `data-slot="ch08.why_growth"` placeholders —
a later model pass fills the slots and keeps the same CSS. Consequence: no sentence in
the HTML asserts a cause, and `tests/test_report.py` pins exactly two `data-judge`
sections with their slot ids so a template edit cannot quietly start editorialising.

**D-27 · Both languages are templates, not translations.** `report.zh-CN.html.j2` and
`report.en-US.html.j2` share `report.css.j2` and the same section order but own their
prose; the number formatter (`render/formatting.py:Fmt`) is the only place that knows
`1.5 万` vs `15K` and `2026-11-24` vs `Nov 24, 2026`. A test asserts the two renders
carry the same figures (`126,587.60`, `1,045`) with different text, which catches a
template that silently loses a row.

**D-28 · Categories are unioned, and a missing category stays empty.** Grouped bars first
took their category order from whichever period had the most rows, so P1's band order
drove a caption that quoted P2, and a band present in one period disappeared from the
other. `charts.py:_union_order` now keeps the current period's order and appends the
rest; where a period genuinely lacks a segment (P1 has no promo phases) the bar is
`NaN` — blank — rather than `0`, because "no promotion ran" is not "a promotion sold
nothing". The caption says which period supplied the segmentation.

**D-29 · The appendix pins both OOXML timestamps.** `docProps/core.xml` carries
`dcterms:created` *and* `dcterms:modified`; pinning only `modified` left the workbook
different on every run. `bundle/appendix.py:_normalise_zip` rewrites both to
`FIXED_STAMP` and every zip entry to 1980-01-01, so two runs produce byte-identical
spreadsheets, HTML, brief and charts.

**D-30 · The archive is reproducible except for its run log.** `bundle.zip` contains
`run.log`, which records `seconds=…`; the archive can therefore never be byte-stable
without lying about the run. `test_report_is_deterministic` compares every entry except
`run.log`, and the docs say so instead of pretending the zip is a hashable artifact.

**D-31 · Root-anchor every output path in `.gitignore`.** The M1 rules were bare
`bundle/`, `out/`, `data/`, `profiles/`. Bare `bundle/` matched *any* directory with that
name, so `src/jdreport/bundle/` — the writer, brief and appendix modules — was silently
untracked: M1's `git add .` skipped them and `git ls-files src/jdreport/bundle` came back
empty while the CLI worked, because the files existed on disk. Rules are now `/bundle/`,
`/out/`, `/data/`, `/profiles/`, `/bundle.zip`, and `check_repo.py` counts the tracked
tree (72 files after M2) so a future package named like an output directory fails loudly
rather than vanishing from the commit.

**D-32 · The report context is built from typed values, never from truthiness.** Two
silent display bugs came from the same habit. `_source_rows` stored `"yes"`/`"no"` as
strings, so `{% if row.encrypted %}` printed "yes" for every file ("no" is truthy) — it
now stores a `bool` and the template picks the word. And the right-censor banner read
`censor.horizon_end` while the check nests its data under `impact.periods[]`, so every
number rendered as `—`; `_censor_context` now lifts the current period's row to the top.
Both were invisible in the JSON and obvious on the page, which is why the report is
reviewed as a screenshot and not only by assertions.

**D-33 · The censoring proxy counts canonical statuses.** The check compared the cleaned
`status` column (values `completed` / `cancelled` / `in_flight`) against the raw export
vocabulary (等待出库, 待收货 …), so the proxy was always `0` and the caveat said "0 orders
were still open" — a wrong number dressed as a caveat. It now matches the canonical
`in_flight` label *and* the raw strings, so it works on cleaned frames and on hand-built
test frames. The banner also states the gap it is talking about: export cut-off
(2026-11-13), window end (2026-11-23), horizon (11-28) and the 57/1,175 orders still open
at the cut-off (4.9%).

**D-34 · The UI is `http.server` + Jinja2, not NiceGUI.** HANDOFF §9.1 lists NiceGUI
first, and for a faster prototype it would be the right call. It would also pull
FastAPI, uvicorn, socket.io and a Vue bundle into the dependency tree — four more
things that must freeze correctly for the portable zip, and none of which this UI
needs: five screens, one run at a time, no realtime channel beyond a 600 ms poll.
`http.server` + the Jinja2 already used by the report keeps the promise that the
install is "Python plus a few wheels", and the whole server is one file you can read
before running it — which matters for a tool whose first sentence is "data never
leaves this machine".

**D-35 · The password lives in the session object and nowhere else.** `Session.unlock`
keeps it in memory so the later read can decrypt; it is never written to the profile,
the bundle, the log or `manifest.json` (which records only `password_persisted:
false`). Sessions are also memory-only: the page keeps its id in `sessionStorage` and
`?session=`, so a server restart means a fresh flow rather than a stale half-state.

**D-36 · Cancellation happens between phases, never mid-write.** The run thread is
not killed — `AnalysisRequest.cancel` is an `Event` that the pipeline checks at each
stage boundary, so a cancel stops at a line that leaves no half-written bundle. A
cancelled run also removes its own `out/ui/<id>` directory: a directory with three of
five artefacts is worse than none, because the next run would zip the survivors.

**D-37 · A digit-run PII pattern is anchored on both sides.** `1[3-9]\d{9}` (phone)
and `\d{17}[\dXx]` (ID card) are compiled as `(?<!\d)(?:…)(?!\d)`. Without the
anchors the pattern matches *inside* a longer number — and a sha256 is mostly digits,
so `1` + `[3-9]` + nine digits turns up in `manifest.json` or the report footer often
enough to block a clean bundle (observed once in 17 runs). That failure mode is
poisonous: the gate is supposed to mean "personal data reached the output", and a
false alarm teaches the user to click through the one alarm that matters. The
regression test pins both directions — a hash fragment must not match, a real number
must.

**D-38 · Ship a 7.3 MB font subset, not a glyph list for our own templates.**
Charts draw Chinese, and matplotlib's default family has no CJK glyphs, so a
machine without a Chinese system font renders every label as boxes — on the
user's machine, the one place we cannot see. `tools/build_fonts.py` therefore
instantiates Noto Sans SC at weight 400 and subsets it to Latin, punctuation,
CJK punctuation, the **whole** U+4E00–U+9FFF block and fullwidth forms. Cutting
it to the glyphs our templates use would be smaller and would turn a customer's
SKU name ("适配 A2 Pro 型 增强版") into boxes. 7.3 MB is the price of the
subset being about the user's data instead of about our templates. The file is
OFL 1.1 (`assets/fonts/OFL.txt`), rebuilt by one command, and `doctor` reports
"内置字体" when it is the source and warns when a system family is being relied
on instead.

**D-39 · The portable build is a copied CPython, not a Nuitka freeze.**
HANDOFF §9.3 asks for Nuitka `--standalone` + a portable zip. This machine has
no C toolchain and no network to fetch one, so the build instead copies a real
CPython 3.12 next to the package and resolves the dependency set from installed
metadata (`importlib.metadata.requires`) rather than a hand-written list — the
hand-written list is how you ship a zip that dies on `ModuleNotFoundError:
annotated_doc`. `tools/build_portable.py` then **runs** the result (`version`,
`doctor --json`, and the launchers' environment) before it writes the zip,
because a portable build that only starts on the build machine is the failure
this replaces.

What that costs: 197 MB unpacked / 70 MB zipped, and the interpreter snapshot is
as current as the machine that built it. What it buys: no compiler, no signing,
no antivirus drama, and a `doctor` that runs from the same bytes the user will
run. If a frozen build is ever needed, the same launcher contract
(`PYTHONHOME`/`PYTHONPATH` → `python.exe -m jdreport`) keeps the tests honest.

## D-40 — Versioning: three numbers, three jobs

**Decision.** The repository carries three independent versions, and each moves for one
reason only:

| Number | Where | Moves when | Bumped this time |
| --- | --- | --- | --- |
| `__version__` (tool) | `src/jdreport/__init__.py`, `pyproject.toml` | a build is handed to someone: patch for fixes, minor for features | `0.1.0 → 0.1.1` |
| `SCHEMA_VERSION` (contract) | `src/jdreport/__init__.py`, `platforms/jd.yaml` | `facts.json` keys are renamed, removed or retyped — additive keys do not count | stays `1.0` |
| profile `schema_version` | `platforms/jd.yaml` | the mapping/rule vocabulary changes shape | stays `1.0` |

**Why three and not one.** A bundle is read months later by a script that only knows the
contract. "Which tool wrote this" and "may I read it at all" are different questions, and
answering them with one number forces a reader either to revalidate everything on every
patch release or to accept a silently renamed key. `manifest.json` and `facts.meta` carry
both, plus `facts_hash`, so an audit can pin all three.

**What a bump costs.** `tool_version` lives inside `facts.meta`, so bumping it changes the
bytes of `expected_facts.json` and `examples/bundle/`. That is deliberate: the golden file
is a real artifact, not a normalised snapshot, and regenerating it is one command
(`tools/make_golden.py`). If the version were excluded from facts, a report could not say
which build produced it — the trade was made for traceability.

**Release mechanics.** `git tag vX.Y.Z` + a GitHub Release carrying
`dist/jdreport-portable-win64.zip`; the repository itself never stores the archive
(70 MB, and GitHub refuses files over 100 MB). The README points at Releases, not at a
path in the tree.

## D-41 — One language control, and it means the whole session

**Decision.** The header carries `语言 / Language:`; changing it sets the session's
language, which (a) renders the interface in it, (b) writes the report in it, and (c)
writes the other language's report too when "同时生成英文报告" is ticked. The page is
rendered server-side in the chosen language and the script draws the rest from the same
dictionary (`src/jdreport/ui/i18n.py`), so there is one table, not a template copy per
language.

**Why not a separate "report language".** The earlier control changed only the report,
which reads as a bug when the surrounding page stays Chinese: a reader who chose English
has stated a preference about the session. Two controls also let the page and its report
disagree, and nothing in the UI would show it.

**Why server-side, not only in the script.** A client-side swap flashes the old language
on first paint — in an English window that looks like a defect, and the reader cannot
know it will fix itself. The page is cheap to render; the session already knows the
language.

**What a new language costs.** One dictionary (`MESSAGES`) plus one `<option>`; the
`tests/test_ui_i18n.py` gate fails the build if the two dictionaries drift, if a key is
empty, or if placeholders (`{n}`) differ between languages. Deliberately not translated:
the generated report's prose lives in its own Jinja templates (`report.<locale>.html.j2`),
and the CLI's terminal output stays bilingual-minimal (`zh` hints with English terms).
