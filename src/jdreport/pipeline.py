"""One analysis run, start to finish.

The order here is the order in HANDOFF §5, and it is not negotiable:

    ingest -> mapping -> clean -> dedup -> checks -> metrics -> invariants -> bundle

Two details are worth calling out because they are easy to get backwards.

**Deduplication happens before line allocation, not after.**  The overlap day
exists in two files; if allocation ran first it would see the same order twice
and split the GMV across the duplicate copies.  So: clean, drop the duplicated
day, then allocate.

**Invariants are computed on the facts that were actually written**, not on
intermediate frames.  A check that passes on a DataFrame the report never sees
proves nothing.

Nothing in this module prints.  It returns a result object; the CLI decides how
to talk to a human.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from .bundle.appendix import write_appendix
from .bundle.brief import write_brief
from .bundle.writer import (
    BundleInput,
    build_facts,
    build_manifest,
    canonical_json,
    render_qa,
    sha256_of,
    write_json,
    zip_bundle,
)
from .checks.engine import CheckContext, CheckResult, blocking, run_checks, summarize
from .checks.rules import RULES
from .clean.dedup import DedupResult, resolve_duplicate_days
from .clean.normalize import (
    CleanStats,
    allocate_lines,
    assert_line_allocation,
    clean_aftersales,
    clean_sales,
    clean_traffic,
    drop_deleted,
)
from .ingest.naming import filename_window
from .ingest.reader import RawTable, read_table
from .mapping.extract import coverage_report, extract_slot, stack
from .mapping.profile import Profile
from .metrics.core import PeriodData, prepare_period
from .metrics.invariants import Invariant, failed, verify
from .periods import Calendar, Period, PriceBands
from .render.charts import render_charts
from .render.report import render_report

log = logging.getLogger("jdreport.pipeline")



class PipelineError(Exception):
    """Something the user can fix: a missing file, an unreadable sheet, no periods."""


class Cancelled(PipelineError):
    """The user stopped the run at a phase boundary; nothing is published."""


class PrivacyViolation(PipelineError):
    """The bundle still contains something that looks personal."""


@dataclass
class AnalysisRequest:
    sales: Sequence[Path]
    aftersales: Sequence[Path] = ()
    traffic: Sequence[Path] = ()
    periods: Sequence[Period] = ()
    profile_path: Path | None = None
    out: Path = Path("bundle")
    locale: str = "zh-CN"
    disable: tuple[str, ...] = ()
    password: str | None = None
    dry_run: bool = False
    report: bool = True
    locales: tuple[str, ...] = ("zh-CN",)
    #: Finding id -> ``"keep"`` when the user chose *not* to apply the repair.
    #: Only the three repairs that touch rows honour it (duplicate day, deleted
    #: status, PII columns); the rest are notes and changing them changes nothing.
    overrides: Mapping[str, str] = field(default_factory=dict)
    #: Finding id -> ISO timestamp of the moment the user accepted it.  Written
    #: to ``manifest.checks[].confirmed_by_user/at``; the CLI leaves it empty.
    confirmations: Mapping[str, str] = field(default_factory=dict)
    #: Stage reporter for the UI (``callable(str)``).  Called between phases so
    #: a person watching a run sees names, not a spinner; never used for numbers.
    progress: Callable[[str], None] | None = None
    #: Cooperative cancellation for the UI.  Checked between phases, so a run
    #: stops at the next boundary instead of being killed mid-write.
    cancel: threading.Event | None = None
    #: filename -> {field: column}.  A manual mapping made on screen 2; it beats
    #: the profile's aliases for that one file and is recorded in the manifest.
    column_overrides: Mapping[str, Mapping[str, str]] = field(default_factory=dict)


@dataclass
class AnalysisResult:
    facts: dict[str, Any]
    manifest: dict[str, Any]
    checks: list[CheckResult]
    invariants: list[Invariant]
    coverage: list[dict[str, Any]] = field(default_factory=list)
    out: Path | None = None
    seconds: float = 0.0
    charts: list[dict[str, Any]] = field(default_factory=list)
    reports: list[Path] = field(default_factory=list)
    archive: Path | None = None
    written: list[Path] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not failed(self.invariants) and not blocking(self.checks)

    @property
    def summary(self) -> dict[str, Any]:
        counts = summarize(self.checks)
        return {
            "checks": counts,
            "invariants": len(self.invariants),
            "invariants_failed": [item.id for item in failed(self.invariants)],
            "blocked": [check.id for check in blocking(self.checks)],
            "facts_hash": sha256_of(self.facts),
        }


def _drop_pii_columns(
    frames: dict[str, pd.DataFrame], profile: Profile
) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """Drop every column the profile declares personal, and say which ones.

    The cleaner only ever projects known fields, so a PII column usually cannot
    reach the facts anyway -- but "usually" is not a privacy guarantee, and the
    manifest has to list what was removed.
    """
    declared = profile.section("privacy", "drop_columns", default={}) or {}
    dropped: list[str] = []
    out = dict(frames)
    for slot, names in declared.items():
        frame = out.get(slot)
        if frame is None:
            continue
        present = [name for name in names if name in frame.columns]
        if not present:
            continue
        out[slot] = frame.drop(columns=present)
        dropped.extend(f"{slot}.{name}" for name in present)
    return out, dropped


def periods_from_filenames(paths: Sequence[Path]) -> list[Period]:
    """Infer windows from ``..._2026-09-24_2026-10-24.xlsx`` style names.

    Only used when the user gave no ``--period``.  Overlapping inferences are
    rejected instead of guessed: two files that share a day are exactly the
    situation where a silent default produces a wrong report.
    """
    found: list[Period] = []
    seen: list[tuple[Any, Any]] = []
    for path in paths:
        window = filename_window(Path(path).name)
        if window is None:
            continue
        start, end = window
        if (start, end) in seen:
            continue
        seen.append((start, end))
        found.append(
            Period(id=f"P{len(found) + 1}", label=f"{start} ~ {end}", start=start, end=end)
        )
    for index, left in enumerate(found):
        for right in found[index + 1 :]:
            if left.start <= right.end and right.start <= left.end:
                raise PipelineError(
                    f"period windows inferred from filenames overlap ({left.id} {left.start}..{left.end} "
                    f"vs {right.id} {right.start}..{right.end}); pass --period explicitly"
                )
    return found



def _repair_impact(
    sales: pd.DataFrame, dedup: DedupResult, *, keep_duplicates: bool
) -> dict[str, dict[str, float]]:
    """What each repair is worth, in money.

    The UI has to answer "if I ignore this, what changes?".  Answering it after
    the fact is impossible -- the rows are gone -- so the amount is measured
    here, before anything is dropped, and attached to the finding.
    """
    impact: dict[str, dict[str, float]] = {}

    deleted_orders = sales[sales["is_deleted"].astype(bool)]
    if not deleted_orders.empty:
        amount = float(deleted_orders.drop_duplicates("order_id")["order_amount"].sum())
        impact["trap.deleted_status_prefix"] = {
            "gmv_if_untreated": round(amount, 2),
            "orders": int(deleted_orders["order_id"].nunique()),
        }

    dropped = sales.drop(index=dedup.frame.index)
    if not dropped.empty:
        # Duplicates never move GMV: the metrics collapse lines to orders by
        # order_id first.  What they do move is pieces and therefore ASP, which
        # is why this "most dangerous" trap has to be measured in units.
        impact["trap.dup_day_across_files"] = {
            "units_if_untreated": int(dropped["qty"].fillna(0).sum()),
            "gmv_if_untreated": 0.0,
            "rows": int(len(dropped)),
            "orders": int(dropped["order_id"].nunique()),
        }
    elif keep_duplicates:
        impact["trap.dup_day_across_files"] = {"units_if_untreated": 0, "gmv_if_untreated": 0.0, "rows": 0, "orders": 0}
    return impact


def _annotate_checks(
    checks: list[CheckResult],
    repair_impact: dict[str, dict[str, float]],
    request: AnalysisRequest,
) -> None:
    """Attach the money at stake, the user's choice and their confirmation."""
    for check in checks:
        extra = repair_impact.get(check.id)
        if extra:
            check.impact = {**check.impact, **extra}
        chosen = request.overrides.get(check.id)
        if chosen:
            check.impact = {**check.impact, "user_choice": chosen}
        stamp = request.confirmations.get(check.id)
        if stamp:
            check.confirmed_by_user = True
            check.confirmed_at = stamp


def analyze(request: AnalysisRequest) -> AnalysisResult:
    started = time.perf_counter()

    def stage(message: str) -> None:
        if request.cancel is not None and request.cancel.is_set():
            raise Cancelled("已取消")
        if request.progress is not None:
            request.progress(message)
    missing = [str(path) for path in (*request.sales, *request.aftersales, *request.traffic) if not Path(path).is_file()]
    if missing:
        listed = "\n  ".join(missing)
        raise PipelineError(f"这些文件找不到：\n  {listed}")
    profile = Profile.load(request.profile_path)
    calendar = Calendar(profile)
    bands = PriceBands(profile)

    periods = sorted(request.periods or periods_from_filenames(request.sales), key=lambda p: p.start)
    if not periods:
        raise PipelineError("no reporting periods: pass --period P1=YYYY-MM-DD:YYYY-MM-DD")
    if not request.sales:
        raise PipelineError("no sales file given (--sales)")

    ingest_cfg = profile.ingest
    encodings = list(ingest_cfg.get("encodings") or ["utf-8-sig", "utf-8", "gbk"])
    probe_rows = int(ingest_cfg.get("header_probe_rows") or 5)

    slots = {
        "sales": list(request.sales),
        "aftersales": list(request.aftersales),
        "traffic": list(request.traffic),
    }
    stage("读取导出文件")
    tables: dict[str, list[RawTable]] = {}
    for slot, paths in slots.items():
        if not paths:
            tables[slot] = []
            continue
        sheet_index = int((profile.slot_config(slot) or {}).get("sheet") or 0)
        tables[slot] = [
            read_table(
                path,
                slot=slot,
                aliases=profile.aliases(slot),
                encodings=encodings,
                probe_rows=probe_rows,
                sheet_index=sheet_index,
                password=request.password,
            )
            for path in paths
        ]

    stage("按 profile 映射字段")
    extracted = {
        slot: extract_slot(items, profile, slot, request.column_overrides)
        for slot, items in tables.items()
    }
    coverage: list[dict[str, Any]] = []
    for slot in ("sales", "aftersales", "traffic"):
        coverage.extend(coverage_report(extracted[slot]))
    raw = {slot: stack(extracted[slot]) for slot in ("sales", "aftersales", "traffic")}
    keep_pii = request.overrides.get("privacy.pii_column") == "keep"
    if keep_pii:
        # The user asked to keep the columns; the bundle gate will stop the run
        # after writing, which is the honest outcome and what the UI warns about.
        dropped_pii = {}
    else:
        raw, dropped_pii = _drop_pii_columns(raw, profile)
    if raw["sales"].empty:
        raise PipelineError("the sales file(s) contain no data rows")

    sales_frame, sales_stats = clean_sales(raw["sales"], profile)
    keep_duplicates = request.overrides.get("trap.dup_day_across_files") == "keep"
    before_dedup = sales_frame if keep_duplicates else None
    stage("清洗、去重")
    dedup = resolve_duplicate_days(sales_frame)
    repair_impact = _repair_impact(sales_frame, dedup, keep_duplicates=keep_duplicates)
    sales_frame = allocate_lines(dedup.frame if not keep_duplicates else before_dedup, sales_stats)
    sales_frame = sales_frame.sort_values(["date", "order_id", "sku_id"], kind="stable").reset_index(
        drop=True
    )

    after_frame, after_stats = (
        clean_aftersales(raw["aftersales"], profile) if not raw["aftersales"].empty else (pd.DataFrame(), CleanStats())
    )
    _traffic_frame, traffic_stats = (
        clean_traffic(raw["traffic"], profile) if not raw["traffic"].empty else (pd.DataFrame(), CleanStats())
    )
    stats = {"sales": sales_stats, "aftersales": after_stats, "traffic": traffic_stats}

    problems = assert_line_allocation(sales_frame)
    if problems:
        raise PipelineError("line allocation does not reconcile: " + "; ".join(problems[:3]))

    context = CheckContext(
        profile=profile,
        calendar=calendar,
        periods=periods,
        tables=tables,
        frames={"sales": sales_frame, "aftersales": after_frame},
        dedup=dedup,
        stats=stats,
        disabled=frozenset(request.disable),
    )
    stage("运行数据体检")
    checks = run_checks(RULES, context, disable=request.disable)
    _annotate_checks(checks, repair_impact, request)

    keep_deleted = request.overrides.get("trap.deleted_status_prefix") == "keep"
    data: dict[str, PeriodData] = {
        period.id: prepare_period(sales_frame, period, drop_deleted_rows=not keep_deleted)
        for period in periods
    }
    row_counts = {
        "sales": int(len(sales_frame)),
        "orders": int(sales_frame["order_id"].nunique()),
        "aftersales": int(len(after_frame)),
    }

    payload = BundleInput(
        profile=profile,
        periods=periods,
        calendar=calendar,
        bands=bands,
        data=data,
        aftersales=after_frame,
        checks=checks,
        invariants=[],
        stats=stats,
        tables=tables,
        locale=request.locale,
        row_counts=row_counts,
        dropped_pii=dropped_pii,
        column_overrides=request.column_overrides,
    )

    stage("计算指标")
    facts = build_facts(payload)
    lines_for_invariants = sales_frame if keep_deleted else drop_deleted(sales_frame)
    invariants = verify(facts, sales_lines=lines_for_invariants)
    facts["invariants"] = [item.as_dict() for item in invariants]
    payload.invariants = invariants

    result = AnalysisResult(
        facts=facts,
        manifest={},
        checks=checks,
        invariants=invariants,
        coverage=coverage,
    )

    if request.dry_run:
        result.seconds = round(time.perf_counter() - started, 3)
        return result

    stage("写入 facts 与 manifest")
    out = Path(request.out)
    out.mkdir(parents=True, exist_ok=True)
    facts_bytes = write_json(out / "facts.json", facts)
    facts_hash = sha256_of(facts)

    manifest = build_manifest(payload, facts, facts_hash=facts_hash)
    unsigned = {key: value for key, value in manifest.items() if key != "bundle_hash"}
    bundle_hash = sha256_of(facts_bytes + canonical_json(unsigned).encode("utf-8"))
    manifest["bundle_hash"] = bundle_hash
    write_json(out / "manifest.json", manifest)

    (out / "qa_flags.md").write_text(render_qa(payload), encoding="utf-8")
    written = [out / "facts.json", out / "manifest.json", out / "qa_flags.md"]

    if request.report:
        stage("生成图表")
        charts = render_charts(facts, out / "charts", locale=request.locale)
        result.charts = charts
        written.extend(sorted((out / "charts").glob("*.png")))
        for locale in dict.fromkeys(request.locales or (request.locale,)):
            target = out / f"report.{locale}.html"
            render_report(facts, manifest, charts, target, locale=locale)
            result.reports.append(target)
            written.append(target)
        written.append(write_brief(facts, manifest, out / "brief.md", locale=request.locale))
        written.append(write_appendix(facts, manifest, out / "appendix.xlsx"))

    # The log records the run, so it is written after everything it describes.
    result.seconds = round(time.perf_counter() - started, 3)
    log_lines = _log_lines(request, result, profile, facts_hash, bundle_hash)
    log_path = out / "run.log"
    log_path.write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    written.append(log_path)

    if request.report:
        result.archive = zip_bundle(out, out.parent / f"{out.name}.zip")
        written.append(result.archive)

    from .checks.rules.privacy import scan_bundle

    hits = scan_bundle(out, profile)
    if hits:
        # The red line is "no PII in a bundle".  A bundle that failed the scan is
        # not a bundle, so remove everything this run wrote before raising: leaving
        # it behind would mean the only artifact on disk is the unsafe one.
        for path in written:
            Path(path).unlink(missing_ok=True)
        sample = ", ".join(sorted({hit["file"] for hit in hits})[:5])
        raise PrivacyViolation(f"bundle contains PII after writing ({len(hits)} hit(s) in {sample})")

    result.written = [Path(path) for path in written]

    result.manifest = manifest
    result.out = out
    return result


def _log_lines(
    request: AnalysisRequest,
    result: AnalysisResult,
    profile: Profile,
    facts_hash: str,
    bundle_hash: str,
) -> list[str]:
    counts = summarize(result.checks)
    lines = [
        f"profile={profile.profile_id} locale={request.locale}",
        f"periods={', '.join(p.id for p in (request.periods or []))}",
        f"checks: {counts.get('block', 0)} block / {counts.get('warn', 0)} warn / {counts.get('info', 0)} info",
        f"invariants: {len(result.invariants) - len(failed(result.invariants))}/{len(result.invariants)} ok",
        f"facts_hash={facts_hash}",
        f"bundle_hash={bundle_hash}",
        f"charts={len(result.charts)}",
        f"reports={', '.join(path.name for path in result.reports) or 'none'}",
        f"seconds={result.seconds}",
    ]
    for item in failed(result.invariants):
        lines.append(f"FAILED invariant {item.id}: {item.detail}")
    return lines


__all__ = [
    "AnalysisRequest",
    "AnalysisResult",
    "PipelineError",
    "PrivacyViolation",
    "analyze",
    "periods_from_filenames",
]
