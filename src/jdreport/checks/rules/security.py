"""Encrypted exports: opened, never remembered.

The file is password-protected, so the pipeline stops and asks.  The password
is used once, in memory, and is not written anywhere -- not to the manifest,
not to the run log, not to the error message.  This check only records *that* a
file was encrypted and that it was opened successfully, which is the fact a
reviewer needs to trust the rows that came out of it.
"""

from __future__ import annotations

from ..engine import CheckContext, CheckResult


def encrypted_file(ctx: CheckContext) -> CheckResult | None:
    encrypted = [
        {"file": table.filename, "slot": slot, "bytes": table.bytes}
        for slot, tables in ctx.tables.items()
        for table in tables
        if table.encrypted
    ]
    if not encrypted:
        return None
    return CheckResult(
        id="trap.encrypted_file",
        level="warn",
        action="note",
        message=(
            f"{len(encrypted)} file(s) are password-protected; the password was supplied at run "
            "time and is not stored"
        ),
        impact={"files": encrypted, "password_persisted": False},
    )


RULES = [encrypted_file]
