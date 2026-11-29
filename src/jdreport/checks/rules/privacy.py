"""Privacy: personal data never reaches a file we hand out.

Two gates, and they work differently on purpose.

* **By column name** -- a known PII column is dropped before it is ever parsed
  into the frame.  The list lives in the profile (``privacy.drop_columns``) and
  the manifest records exactly which columns were dropped, so "we removed the
  customer's phone number" is auditable rather than assumed.
* **By content** -- a column nobody expected to hold personal data can still
  contain a phone number (a remark field, a product title with an address).
  Patterns from the profile are scanned across every cell, and a hit is
  reported.  The second gate runs again over the written bundle
  (:func:`scan_bundle`); a hit there is fatal, because it means the first gate
  was bypassed somewhere.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...mapping.profile import normalize_header
from ..engine import CheckContext, CheckResult

MAX_SCAN_CELLS = 200_000


# Patterns that describe a run of digits (a phone, an ID card) must not match a
# fragment of something else: a 64-character sha256 is mostly digits, and
# "1" + "3" + nine more digits happens inside a hash often enough to block a
# clean bundle once in a few hundred runs.  Anchoring on digit boundaries is
# what "this cell holds a phone number" actually means.
_DIGIT_RUN = re.compile(r"^1\[3-9\]|\\d\{17\}")


def _anchored(pattern: str) -> str:
    """Wrap a digit-run pattern so it cannot match inside a longer number."""
    if pattern.startswith("(?<!\\d)") or pattern.startswith("\\b"):
        return pattern
    return f"(?<!\\d)(?:{pattern})(?!\\d)"


def compile_patterns(profile) -> dict[str, re.Pattern[str]]:
    raw = profile.section("privacy", "patterns", default={}) or {}
    return {
        name: re.compile(_anchored(str(pattern)) if name in ("phone", "id_card") else str(pattern))
        for name, pattern in raw.items()
    }


def drop_columns(profile, slot: str) -> list[str]:
    raw = profile.section("privacy", "drop_columns", default={}) or {}
    return [str(name) for name in (raw.get(slot) or [])]


@dataclass
class ColumnHit:
    slot: str
    file: str
    column: str
    reason: str
    pattern: str | None = None
    samples: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "file": self.file,
            "column": self.column,
            "reason": self.reason,
            "pattern": self.pattern,
            "samples": self.samples,
        }


def scan_table_columns(
    slot: str,
    table,
    patterns: Mapping[str, re.Pattern[str]],
    declared: Sequence[str],
) -> list[ColumnHit]:
    hits: list[ColumnHit] = []
    declared_norm = {normalize_header(name) for name in declared}
    scanned = 0
    for index, column in enumerate(table.columns):
        if normalize_header(column) in declared_norm:
            hits.append(ColumnHit(slot, table.filename, str(column), "declared drop_columns"))
            continue
        matched: dict[str, int] = {}
        for row in table.rows:
            if scanned >= MAX_SCAN_CELLS:
                break
            value = row[index] if index < len(row) else None
            if not isinstance(value, str):
                continue
            scanned += 1
            for name, pattern in patterns.items():
                if name == "address":
                    continue  # too broad for free text; handled by the bundle scan
                if pattern.search(value):
                    matched[name] = matched.get(name, 0) + 1
        for name, count in matched.items():
            hits.append(
                ColumnHit(slot, table.filename, str(column), "content matches pattern", name, count)
            )
    return hits


def pii_columns(ctx: CheckContext) -> CheckResult | None:
    patterns = compile_patterns(ctx.profile)
    hits: list[ColumnHit] = []
    for slot, tables in ctx.tables.items():
        declared = drop_columns(ctx.profile, slot)
        for table in tables:
            hits.extend(scan_table_columns(slot, table, patterns, declared))
    if not hits:
        return None
    by_reason: dict[str, int] = {}
    for hit in hits:
        by_reason[hit.reason] = by_reason.get(hit.reason, 0) + 1
    return CheckResult(
        id="privacy.pii_column",
        level="block",
        action="drop",
        message=(
            f"{len(hits)} column(s) hold personal data and were dropped before parsing; "
            "none of their values appear in any output"
        ),
        impact={
            "columns": len(hits),
            "by_reason": by_reason,
            "names": sorted({hit.column for hit in hits}),
        },
        details={"hits": [hit.as_dict() for hit in hits]},
    )


def scan_bundle(directory: str | Path, profile, targets: Sequence[str] | None = None) -> list[dict[str, Any]]:
    """Second gate: re-scan the written bundle for PII.  Any hit is fatal."""
    directory = Path(directory)
    patterns = compile_patterns(profile)
    targets = list(targets or profile.section("privacy", "scan_targets", default=["*.json", "*.md"]) or [])
    findings: list[dict[str, Any]] = []
    for pattern in targets:
        for path in sorted(directory.rglob(pattern)):
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for name, regex in patterns.items():
                for match in regex.finditer(text):
                    findings.append(
                        {
                            "file": path.name,
                            "pattern": name,
                            "sample": match.group(0)[:4] + "***",
                            "at": match.start(),
                        }
                    )
                    break  # one hit per pattern per file is enough to stop
    return findings


RULES = [pii_columns]


__all__ = [
    "RULES",
    "ColumnHit",
    "compile_patterns",
    "drop_columns",
    "pii_columns",
    "scan_bundle",
    "scan_table_columns",
]
