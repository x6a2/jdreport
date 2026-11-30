"""Assertions a shop owner can write, with the rows that broke them.

The eight traps are things this pipeline knows how to *repair*.  These are
things it cannot repair but should not silently accept: a status word nobody
has seen before, an amount that is negative, a column that is 30 % empty this
month but 2 % last month.  Each rule is declared in the platform profile, so a
user can add one without touching Python, and each failure carries a few of the
offending rows -- a count alone forces the reader to go looking.

Sample rows are built from the mapped fields only and never include buyer
columns: an assertion report is evidence, not a data export (D-04).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import pandas as pd

from ...mapping.profile import Profile
from ..engine import CheckResult

__all__ = ["SAMPLES", "Assertion", "ProfileAssertions", "evaluate", "parse_assertions"]

#: How many offending rows travel with a finding.
SAMPLES = 5

#: Fields never echoed in a sample, even when an assertion names them.
_NEVER_SAMPLED = frozenset({"buyer_account", "buyer_hash", "order_id"})

_RULES = ("not_null", "max_null_share", "min", "max", "between", "allowed", "unique")


@dataclass(frozen=True)
class Assertion:
    id: str
    rule: str
    level: str
    action: str
    field: str | None = None
    value: Any = None
    slot: str = "sales"
    message: str | None = None

    def describe(self) -> str:
        if self.message:
            return self.message
        if self.rule == "not_null":
            return f"{self.field} must always be present"
        if self.rule == "max_null_share":
            return f"{self.field} may be at most {float(self.value):.1%} empty"
        if self.rule == "min":
            return f"{self.field} must be at least {self.value}"
        if self.rule == "max":
            return f"{self.field} must be at most {self.value}"
        if self.rule == "between":
            low, high = self.value
            return f"{self.field} must be between {low} and {high}"
        if self.rule == "allowed":
            return f"{self.field} must be one of {', '.join(map(str, self.value))}"
        if self.rule == "unique":
            return f"{self.field} must be unique"
        return f"{self.field}: {self.rule}"


def parse_assertions(profile: Profile) -> list[Assertion]:
    """Read `assertions:` from the profile; an unknown rule is a hard error.

    A typo in a rule name must fail loudly here, at load time, not silently
    skip a check the user believed was running.
    """
    raw = profile.section("assertions", default=None)
    if not raw:
        return []
    if not isinstance(raw, list):
        raise ValueError("assertions: must be a list")
    out: list[Assertion] = []
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise ValueError(f"assertions[{index}] must be a mapping")
        rule = str(item.get("rule") or "")
        if rule not in _RULES:
            raise ValueError(
                f"assertions[{index}]: unknown rule {rule!r}; expected one of {', '.join(_RULES)}"
            )
        field = item.get("field")
        if not field:
            raise ValueError(f"assertions[{index}]: rule {rule!r} needs a field")
        out.append(
            Assertion(
                id=str(item.get("id") or f"assert.{field}.{rule}"),
                rule=rule,
                level=str(item.get("level") or "warn"),
                action=str(item.get("action") or "note"),
                field=str(field) if field else None,
                value=item.get("value"),
                slot=str(item.get("slot") or "sales"),
                message=item.get("message"),
            )
        )
    return out


def _series(frame: pd.DataFrame, field: str) -> pd.Series | None:
    if field not in frame.columns:
        return None
    return frame[field]


def _blank(series: pd.Series) -> pd.Series:
    # pandas 3 gives text columns the `str` dtype, not `object`, so a
    # dtype check here would silently treat every blank string as a value.
    blank = series.isna()
    try:
        return blank | (series.astype("string").str.strip() == "")
    except (TypeError, ValueError):  # pragma: no cover - exotic dtypes
        return blank


def _samples(frame: pd.DataFrame, mask: pd.Series, field: str) -> list[dict[str, Any]]:
    """A few offending rows, named by order id and the offending value."""
    out: list[dict[str, Any]] = []
    if not mask.any():
        return out
    subset = frame.loc[mask].head(SAMPLES)
    for _, row in subset.iterrows():
        item: dict[str, Any] = {}
        if "order_id" in frame.columns:
            item["order_id"] = str(row.get("order_id"))
        if field not in _NEVER_SAMPLED:
            value = row.get(field)
            item["value"] = None if pd.isna(value) else str(value)
        out.append(item)
    return out


def _evaluate_one(assertion: Assertion, frame: pd.DataFrame) -> CheckResult | None:
    if frame.empty:
        return None
    field = assertion.field or ""
    series = _series(frame, field)
    if series is None:
        return CheckResult(
            id=assertion.id,
            level=assertion.level,
            action=assertion.action,
            message=f"{field} is not in the cleaned data, so this assertion could not run",
            impact={"field_missing": True},
            details={"rule": assertion.rule, "field": field},
        )

    total = int(len(frame))
    mask: pd.Series | None = None
    impact: dict[str, Any] = {"rows": total}

    if assertion.rule == "not_null":
        mask = _blank(series)
        impact["blank_rows"] = int(mask.sum())
    elif assertion.rule == "max_null_share":
        mask = _blank(series)
        blank = int(mask.sum())
        share = blank / total if total else 0.0
        impact.update(
            {"blank_rows": blank, "blank_share": round(share, 4), "limit": float(assertion.value)}
        )
        if share <= float(assertion.value):
            return None
    elif assertion.rule == "min":
        numeric = pd.to_numeric(series, errors="coerce")
        mask = numeric < float(assertion.value)
        impact["below"] = int(mask.sum())
    elif assertion.rule == "max":
        numeric = pd.to_numeric(series, errors="coerce")
        mask = numeric > float(assertion.value)
        impact["above"] = int(mask.sum())
    elif assertion.rule == "between":
        low, high = assertion.value
        numeric = pd.to_numeric(series, errors="coerce")
        mask = (numeric < float(low)) | (numeric > float(high))
        impact.update({"outside": int(mask.sum()), "low": float(low), "high": float(high)})
    elif assertion.rule == "allowed":
        allowed = {str(v) for v in assertion.value}
        text = series.astype("string")
        mask = ~text.isin(allowed) & ~_blank(series)
        impact["unexpected"] = int(mask.sum())
    elif assertion.rule == "unique":
        mask = series.duplicated(keep=False) & ~_blank(series)
        impact["duplicated_rows"] = int(mask.sum())
    else:  # pragma: no cover - parse_assertions rejects these already
        return None

    offending = int(mask.sum()) if mask is not None else 0
    if offending == 0:
        return None
    samples = _samples(frame, mask, field)
    impact["sample_rows"] = len(samples)
    return CheckResult(
        id=assertion.id,
        level=assertion.level,
        action=assertion.action,
        message=assertion.describe(),
        impact=impact,
        details={"rule": assertion.rule, "field": field, "samples": samples},
    )


def evaluate(
    assertions: Sequence[Assertion], frames: Mapping[str, pd.DataFrame]
) -> list[CheckResult]:
    """Run every assertion against its slot; a missing slot is reported once."""
    out: list[CheckResult] = []
    missing_slots: set[str] = set()
    for assertion in assertions:
        frame = frames.get(assertion.slot)
        if frame is None:
            missing_slots.add(assertion.slot)
            continue
        result = _evaluate_one(assertion, frame)
        if result is not None:
            out.append(result)
    for slot in sorted(missing_slots):
        out.append(
            CheckResult(
                id=f"assert.slot.{slot}",
                level="warn",
                action="note",
                message=f"assertions target the {slot} slot, which this run does not have",
                impact={"slot": slot},
                details={},
            )
        )
    return out


class ProfileAssertions:
    """The single rule that carries every `assertions:` entry in the profile.

    It returns one finding per failing assertion, so `--disable assert.x` turns
    off exactly that one and leaves its neighbours running.
    """

    id = "assert.profile"
    level = "warn"
    action = "note"

    def run(self, ctx: Any) -> list[CheckResult]:
        assertions = parse_assertions(ctx.profile)
        if not assertions:
            return []
        frames = {
            slot: ctx.frames.get(slot) for slot in ("sales", "aftersales") if slot in ctx.frames
        }
        return evaluate(assertions, frames)
