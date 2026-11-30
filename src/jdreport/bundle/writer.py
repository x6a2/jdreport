"""Assemble ``facts.json`` and ``manifest.json``.

``facts.json`` is the only thing the report is allowed to read: every number in
it was computed once, by the modules upstream, and nothing here recalculates --
this file arranges, rounds and annotates.  That is deliberate.  A report that
does its own arithmetic drifts away from the data, and two charts in the same
document end up disagreeing.

``manifest.json`` is the provenance: which files, which bytes, which header row,
which checks fired and what was done about them, and a hash of the facts so a
reader can tell whether the brief in front of them matches the JSON beside it.

Both are deterministic.  No timestamps are written into either, so two runs on
the same inputs produce byte-identical output and the golden test can compare
them.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from .. import SCHEMA_VERSION, __version__
from ..checks.engine import CheckResult, summarize
from ..clean.normalize import CleanStats
from ..ingest.reader import RawTable
from ..mapping.profile import Profile
from ..metrics.aftersales import link_services
from ..metrics.cohorts import retention_metrics
from ..metrics.core import (
    PeriodData,
    cv_of,
    daily_series,
    decompose_growth,
    hourly_series,
    order_value_hist,
    peak_day,
    sales_metrics,
    segment_series,
    weekday_series,
)
from ..metrics.invariants import Invariant
from ..metrics.quality import column_profile, drift, worst_columns
from ..metrics.structure import (
    apply_dimensions,
    cross_period_sku,
    dimension_table,
    sku_table,
    structure_metrics,
)
from ..periods import Calendar, Period, PriceBands


def canonical_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def sha256_of(data: Any) -> str:
    if isinstance(data, (bytes, bytearray)):
        return hashlib.sha256(data).hexdigest()
    return hashlib.sha256(canonical_json(data).encode("utf-8")).hexdigest()


@dataclass
class BundleInput:
    profile: Profile
    periods: Sequence[Period]
    calendar: Calendar
    bands: PriceBands
    data: Mapping[str, PeriodData]
    aftersales: pd.DataFrame
    checks: Sequence[CheckResult]
    invariants: Sequence[Invariant]
    stats: Mapping[str, CleanStats]
    tables: Mapping[str, Sequence[RawTable]]
    locale: str = "zh-CN"
    row_counts: Mapping[str, int] | None = None
    dropped_pii: Sequence[str] = ()
    column_overrides: Mapping[str, Mapping[str, str]] = field(default_factory=dict)


def _delta(new: float | None, old: float | None) -> dict[str, Any]:
    if new is None or old is None:
        return {"value": None, "pct": None, "reason": "one side is missing"}
    pct = None
    if old:
        pct = round((new - old) / abs(old), 6)
    return {"value": round(new - old, 4), "pct": pct}


def build_facts(payload: BundleInput) -> dict[str, Any]:
    periods = list(payload.periods)
    ids = [p.id for p in periods]

    metrics: dict[str, Any] = {}
    series: dict[str, Any] = {}
    segments: dict[str, Any] = {}
    dimensions: dict[str, Any] = {}
    aftersales: dict[str, Any] = {}
    columns: dict[str, Any] = {}

    structure_by_period: dict[str, dict[str, Any]] = {}
    # Dimensions must be attached before anything reads them: structure_metrics
    # counts distinct variants, and the segment tables need price_band labels.
    for ident in ids:
        data = payload.data[ident]
        data = PeriodData(
            period=data.period,
            lines=apply_dimensions(data.lines, payload.profile, payload.bands),
            orders=data.orders,
        )
        payload.data[ident] = data

    for ident in ids:
        structure_by_period[ident] = structure_metrics(payload.data[ident], payload.bands)

    for index, period in enumerate(periods):
        data = payload.data[period.id]
        lines = data.lines

        sales = sales_metrics(data, payload.calendar)
        structure = dict(structure_by_period[period.id])
        if index > 0:
            previous = periods[index - 1]
            structure.update(cross_period_sku(data, payload.data[previous.id], previous.id))
        else:
            # No earlier period to compare with: the metric does not exist yet,
            # and "not applicable" is null with a reason, never 0.
            structure.update(
                {
                    "new_skus": [],
                    "new_sku_gmv_share": None,
                    "churned_skus": [],
                    "churned_sku_share": None,
                }
            )
        metrics[period.id] = {"sales": sales, "structure": structure}

        series[period.id] = {
            "daily": daily_series(data, payload.calendar, payload.locale),
            "hourly": hourly_series(data),
            "weekday": weekday_series(data, payload.locale),
            "order_value_hist": order_value_hist(data.orders),
        }
        series[period.id]["cv"] = cv_of(series[period.id]["daily"])
        series[period.id]["peak_day"] = peak_day(series[period.id]["daily"])
        segments[period.id] = segment_series(data, payload.calendar)
        columns[period.id] = {
            "sales": column_profile(lines, list(payload.profile.fields("sales"))),
            "aftersales": column_profile(
                link_services(data, payload.aftersales),
                list(payload.profile.fields("aftersales")),
            ),
        }
        dimensions[period.id] = {
            "variant": dimension_table(lines, "variant"),
            "brand": dimension_table(lines, "brand"),
            "price_band": dimension_table(lines, "price_band", "price_band_label"),
            # Not a report dimension (it would be one bar per SKU), but the
            # appendix and the concentration curve both need it, and neither
            # is allowed to read the cleaned frames.
            "sku": sku_table(lines),
        }
        aftersales[period.id] = _aftersales_for(
            payload, data, estimated=_is_estimated(payload.checks)
        )

    retention: dict[str, Any] = {}
    if len(periods) >= 2:
        retention = retention_metrics(payload.data[periods[-2].id], payload.data[periods[-1].id])
    else:
        # Not an error: a single-period run has no "returning buyer" to count.
        # Recorded so the report can say why the section is empty instead of
        # rendering a blank chart.
        retention = {"_reason": "needs two periods to compare buyers across periods"}

    deltas: dict[str, Any] = {}
    if len(periods) >= 2:
        left, right = periods[-2].id, periods[-1].id
        for field in ("gmv", "gmv_daily", "orders", "aov", "units", "asp"):
            deltas[field] = _delta(
                metrics[right]["sales"].get(field), metrics[left]["sales"].get(field)
            )
        deltas["as_rate"] = _delta(
            aftersales[right].get("as_rate"), aftersales[left].get("as_rate")
        )
        deltas["decomposition"] = decompose_growth(metrics[left]["sales"], metrics[right]["sales"])
        # Composition drift answers "what changed in the mix", which a total
        # cannot: the same GMV can hide a different portfolio of statuses.
        deltas["mix"] = drift(
            (columns.get(left) or {}).get("sales") or [],
            (columns.get(right) or {}).get("sales") or [],
        )

    facts: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "meta": {
            "tool": "jdreport",
            "tool_version": __version__,
            "profile_id": payload.profile.profile_id,
            "locale": payload.locale,
            "dimension_order": payload.profile.section(
                "facts", "dimension_order", default=["variant", "brand", "price_band"]
            ),
            "row_counts": dict(payload.row_counts or {}),
        },
        "periods": [
            {
                **period.as_dict(),
                "promo_days": len(payload.calendar.promo_dates(period)),
                "holiday_days": len(payload.calendar.holiday_dates(period)),
            }
            for period in periods
        ],
        "deltas": deltas,
        "metrics": metrics,
        "dimensions": dimensions,
        "series": series,
        "segments": segments,
        "columns": columns,
        "retention": retention,
        "aftersales": aftersales,
        "nulls": _collect_nulls(payload, metrics, series),
        "checks": [check.as_dict() for check in payload.checks],
        "invariants": [item.as_dict() for item in payload.invariants],
    }
    return _scrub(facts)


def _aftersales_for(payload: BundleInput, data: PeriodData, *, estimated: bool) -> dict[str, Any]:
    from ..metrics.aftersales import aftersales_metrics

    after = payload.aftersales
    if after is None or getattr(after, "empty", True) or len(after) == 0:
        # No after-sales export in this run is not the same as "no after-sales":
        # every rate here would be 0/0.  Null with a reason beats a fake zero.
        return {
            "_reason": "no after-sales export in this run; after-sales metrics were not computed"
        }
    return aftersales_metrics(data, after, payload.profile, estimated=estimated)


def _is_estimated(checks: Sequence[CheckResult]) -> bool:
    for check in checks:
        if check.id == "trap.aftersales_right_censor":
            return bool((check.impact or {}).get("estimated", False))
    return False


def _collect_nulls(
    payload: BundleInput,
    metrics: Mapping[str, Any],
    series: Mapping[str, Any],
) -> list[dict[str, Any]]:
    nulls: list[dict[str, Any]] = []
    for slot, stats in payload.stats.items():
        for null_field, count in sorted(stats.nulls.items()):
            rows = stats.rows_in or 0
            if count and count >= rows:
                nulls.append(
                    {
                        "path": f"clean.{slot}.{null_field}",
                        "reason": f"no value in any of the {rows} rows",
                        "rows": count,
                    }
                )
    for period_id, bundle in metrics.items():
        for group, values in bundle.items():
            for metric_name, value in values.items():
                if value is None:
                    if metric_name.startswith(("new_sku", "churned_sku")):
                        reason = "no earlier period to compare with"
                    elif metric_name.startswith("top") and "pct" in metric_name:
                        reason = "no SKU has a positive GMV share"
                    else:
                        reason = "denominator is zero or empty"
                    nulls.append(
                        {"path": f"metrics.{period_id}.{group}.{metric_name}", "reason": reason}
                    )
        cv = (series.get(period_id) or {}).get("cv")
        if cv is None:
            nulls.append(
                {"path": f"series.{period_id}.cv", "reason": "fewer than two days of data"}
            )
    return nulls


def _scrub(node: Any) -> Any:
    """Replace NaN/Infinity with null so the file is valid JSON everywhere."""
    if isinstance(node, dict):
        return {key: _scrub(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_scrub(value) for value in node]
    if isinstance(node, float):
        if node != node or node in (float("inf"), float("-inf")):
            return None
        return node
    if isinstance(node, (pd.Timestamp,)):
        return node.isoformat()
    return node


def build_manifest(
    payload: BundleInput,
    facts: Mapping[str, Any],
    *,
    facts_hash: str,
    bundle_hash: str | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    sources: list[dict[str, Any]] = []
    for slot, tables in payload.tables.items():
        for table in tables:
            sources.append(
                {
                    "slot": slot,
                    "filename": table.filename,
                    "sha256": table.sha256,
                    "bytes": table.bytes,
                    "rows": table.n_rows,
                    "sheets": table.sheets,
                    "header_row": table.header_row,
                    "encrypted": table.encrypted,
                    "encoding": table.encoding,
                    "columns": len(table.columns),
                }
            )
    return {
        "schema_version": SCHEMA_VERSION,
        "tool_version": __version__,
        "locale": payload.locale,
        "periods": [period.as_dict() for period in payload.periods],
        "sources": sources,
        "mapping": {
            "profile_id": payload.profile.profile_id,
            "profile_path": Path(payload.profile.path).name,
            "dropped_pii_columns": [str(name) for name in payload.dropped_pii],
            # manual field -> column choices made on the UI's mapping screen
            "overrides": {
                str(filename): {str(field): str(column) for field, column in fields.items()}
                for filename, fields in (payload.column_overrides or {}).items()
            }
            if payload.column_overrides
            else {},
        },
        "checks": [check.as_dict() for check in payload.checks],
        "check_summary": summarize(payload.checks),
        "invariants": [item.as_dict() for item in payload.invariants],
        "dimensions": payload.profile.section(
            "facts", "dimension_order", default=["variant", "brand", "price_band"]
        ),
        "facts_hash": facts_hash,
        # Only when the caller asked for it: a timestamp in the bundle makes
        # two runs differ, and a report you cannot diff is a report you cannot
        # review.  `--stamp` writes it; the default is byte-stable.
        **({"generated_at": generated_at} if generated_at else {}),
        "bundle_hash": bundle_hash,
    }


def write_json(path: Path, data: Mapping[str, Any]) -> bytes:
    text = json.dumps(_scrub(dict(data)), ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    path.write_text(text, encoding="utf-8")
    return text.encode("utf-8")


def write_bundle(
    out_dir: str | Path,
    payload: BundleInput,
    *,
    log_lines: Sequence[str] = (),
    generated_at: str | None = None,
) -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    facts = build_facts(payload)
    write_json(out / "facts.json", facts)
    facts_hash = sha256_of(facts)
    manifest = build_manifest(payload, facts, facts_hash=facts_hash, generated_at=generated_at)
    write_json(out / "manifest.json", manifest)
    if log_lines:
        (out / "run.log").write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    (out / "qa_flags.md").write_text(render_qa(payload), encoding="utf-8")
    return {"facts": facts, "manifest": manifest, "facts_hash": facts_hash}


LEVEL_MARK = {"info": "INFO", "warn": "WARN", "block": "BLOCK"}


def _impact_cell(impact: dict[str, object]) -> str:
    """A few numbers beat an adjective: show the ones a reader would ask for."""
    preferred = (
        "rows",
        "rows_dropped",
        "row_share",
        "orders",
        "cells",
        "columns",
        "files",
        "overstatement",
        "estimated",
    )

    def render(key: str, value: object) -> str:
        if isinstance(value, bool):
            return f"{key}={str(value).lower()}"
        if isinstance(value, float):
            if 0 < abs(value) < 1:
                return f"{key}={value:.4g}"
            return f"{key}={value:,.2f}"
        if key == "sub_checks" and isinstance(value, list):
            broken = [str(sub.get("sub_check")) for sub in value if not sub.get("comparable", True)]
            return f"sub_checks={len(value)}" + (
                f" (differ: {', '.join(broken)})" if broken else ""
            )
        if isinstance(value, (list, tuple)):
            return f"{key}={len(value)}"
        if isinstance(value, dict):
            return f"{key}={len(value)}"
        return f"{key}={value}"

    parts: list[str] = []
    for key in preferred:
        if key in impact and len(parts) < 4:
            parts.append(render(key, impact[key]))
    for key, value in impact.items():
        if len(parts) >= 4:
            break
        if key in preferred or key.endswith("_detail"):
            continue
        parts.append(render(key, value))
    return ", ".join(parts)


def render_qa(payload: BundleInput, facts: Mapping[str, Any] | None = None) -> str:
    lines: list[str] = ["# QA flags", ""]
    counts = summarize(payload.checks)
    lines.append(
        f"{len(payload.checks)} checks: {counts.get('block', 0)} block, "
        f"{counts.get('warn', 0)} warn, {counts.get('info', 0)} info."
    )
    lines.append("")
    lines.append("| level | id | action | impact | what |")
    lines.append("|---|---|---|---|---|")
    for check in payload.checks:
        mark = LEVEL_MARK.get(check.level, "?")
        message = check.message.replace("|", "\\|")
        impact = _impact_cell(check.impact).replace("|", "\\|")
        lines.append(f"| {mark} | `{check.id}` | {check.action} | {impact} | {message} |")
    lines.append("")
    if facts:
        lines.extend(_column_quality_lines(facts))
    lines.append("## Invariants")
    lines.append("")
    for item in payload.invariants:
        state = "ok" if item.ok else "FAILED"
        lines.append(f"- `{item.id}` — {state} — {item.detail}")
    lines.append("")
    return "\n".join(lines)


def _column_quality_lines(facts: Mapping[str, Any]) -> list[str]:
    """The fields a reader should distrust first: emptiest, then most repeated."""
    periods = list(facts.get("periods") or [])
    if not periods:
        return []
    ident = str(periods[-1].get("id"))
    block = (facts.get("columns") or {}).get(ident) or {}
    out: list[str] = ["## Column quality (worst first)", ""]
    shown = 0
    for slot in ("sales", "aftersales"):
        ranked = worst_columns(list(block.get(slot) or []), limit=8)
        for row in ranked:
            share = row.get("share")
            share_text = f"{share:.1%}" if isinstance(share, (int, float)) else "n/a"
            notes = ", ".join(row.get("notes") or [])
            out.append(
                f"- `{slot}.{row.get('field')}` — filled {share_text} "
                f"({row.get('filled')}/{row.get('total')}), {row.get('distinct')} distinct"
                + (f" — {notes}" if notes else "")
            )
            shown += 1
    if not shown:
        return [*out[:2], "- no mapped field is empty or single-valued", ""]
    out.append("")
    out.append("Full table in appendix.xlsx (sheet `Columns`).")
    out.append("")
    return out


def zip_bundle(bundle_dir: Path, zip_path: Path) -> Path:
    """Zip a finished bundle with fixed metadata, so the archive is reproducible.

    Entries are sorted and stamped 1980-01-01; a ZIP that carries mtimes would
    make "same inputs, same bytes" false for the archive even when every file
    inside it is identical.
    """
    bundle_dir = Path(bundle_dir)
    zip_path = Path(zip_path)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    entries = sorted(path for path in bundle_dir.rglob("*") if path.is_file())
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in entries:
            name = path.relative_to(bundle_dir).as_posix()
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, path.read_bytes())
    return zip_path


__all__ = [
    "BundleInput",
    "build_facts",
    "build_manifest",
    "canonical_json",
    "render_qa",
    "sha256_of",
    "write_bundle",
    "write_json",
    "zip_bundle",
]
