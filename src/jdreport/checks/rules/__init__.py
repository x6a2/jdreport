"""Rule registry.

Order matters for readability of the QA report: file-level facts first, then
row-level repairs, then cross-period judgement.  Ids are stable and are the
contract with ``--disable`` and with the mutation tests.
"""

from __future__ import annotations

from collections.abc import Callable

from ..engine import CheckContext, CheckResult, FunctionRule
from . import aftersales, comparability, privacy, sales, security


def _wrap(func: Callable[[CheckContext], CheckResult | None], ident: str, level: str, action: str) -> FunctionRule:
    return FunctionRule(id=ident, level=level, action=action, func=func)  # type: ignore[arg-type]


RULES: list[FunctionRule] = [
    _wrap(security.encrypted_file, "trap.encrypted_file", "warn", "note"),
    _wrap(sales.header_offset, "trap.header_offset", "warn", "note"),
    _wrap(sales.dup_day_across_files, "trap.dup_day_across_files", "warn", "drop"),
    _wrap(sales.numeric_with_text, "trap.numeric_with_text", "warn", "note"),
    _wrap(sales.deleted_status_prefix, "trap.deleted_status_prefix", "info", "drop"),
    _wrap(sales.multi_sku_amount_dup, "trap.multi_sku_amount_dup", "info", "note"),
    _wrap(privacy.pii_columns, "privacy.pii_column", "block", "drop"),
    _wrap(aftersales.right_censor, "trap.aftersales_right_censor", "warn", "note"),
    _wrap(aftersales.orphan_services, "aftersales.orphan_services", "warn", "review"),
    _wrap(aftersales.duplicate_services, "aftersales.duplicate_services", "warn", "drop"),
    _wrap(comparability.comparability, "trap.comparability", "warn", "note"),
]

RULE_IDS: list[str] = [rule.id for rule in RULES]


def rule_ids() -> list[str]:
    return list(RULE_IDS)


__all__ = ["RULES", "RULE_IDS", "rule_ids"]
