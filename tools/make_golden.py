"""Regenerate the golden facts from the fixture.

The golden file is never written by hand.  It is whatever the pipeline produces
today, captured so that tomorrow's change can be shown to be a change.  When the
output is *supposed* to move (a new metric, a fixed rule), run this tool and
review the diff like any other change.

    python tools/make_golden.py            # rewrite the golden file
    python tools/make_golden.py --check    # exit 1 if it would change
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

FIXTURES = ROOT / "tests" / "fixtures"
GOLDEN = FIXTURES / "expected_facts.json"

# The fixture's encrypted sales file uses this password.  This is test data and
# the only place the string is allowed to exist outside make_fixture.py.
FIXTURE_PASSWORD = "fixture-pass-2026"

PERIODS = ("P1=2026-09-24:2026-10-23", "P2=2026-10-24:2026-11-23")


def fixture_paths() -> tuple[list[Path], list[Path], list[Path]]:
    sales = sorted(FIXTURES.glob("sales_*.xlsx"))
    aftersales = sorted(FIXTURES.glob("aftersales_*.xlsx"))
    traffic = sorted(FIXTURES.glob("traffic_*.csv"))
    if not sales:
        raise SystemExit(f"no fixtures in {FIXTURES}; run tools/make_fixture.py first")
    return sales, aftersales, traffic


def run(facts_dir: Path) -> dict:
    from jdreport.periods import parse_periods
    from jdreport.pipeline import AnalysisRequest, analyze

    sales, aftersales, traffic = fixture_paths()
    result = analyze(
        AnalysisRequest(
            sales=sales,
            aftersales=aftersales,
            traffic=traffic,
            periods=parse_periods(list(PERIODS)),
            out=facts_dir,
            password=FIXTURE_PASSWORD,
        )
    )
    if not result.ok:
        failed = [item.id for item in result.invariants if not item.ok]
        raise SystemExit(f"pipeline output is not trustworthy: {failed}")
    return result.facts


def serialise(facts: dict) -> str:
    return json.dumps(facts, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=GOLDEN)
    parser.add_argument("--check", action="store_true", help="do not write; fail if different")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="jdreport-golden-") as tmp:
        facts = run(Path(tmp) / "bundle")
    text = serialise(facts)

    if args.check:
        if not args.out.exists():
            print(f"golden missing: {args.out}", file=sys.stderr)
            return 1
        current = args.out.read_text(encoding="utf-8")
        if current != text:
            print(f"golden is stale: {args.out} differs from the pipeline", file=sys.stderr)
            return 1
        print(f"golden is current: {args.out}")
        return 0

    args.out.write_text(text, encoding="utf-8")
    size = args.out.stat().st_size
    invariants = facts.get("invariants", [])
    print(f"wrote {args.out} ({size:,} bytes, {len(invariants)} invariants, {len(facts.get('checks', []))} checks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
