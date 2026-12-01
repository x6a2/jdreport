"""Test-wide paths and helpers.

``tools/`` is a scripts directory, not an installed package, so tests import the
fixture generator by putting it on ``sys.path``.

The pipeline fixture is session-scoped: one run produces facts for the golden
comparison, the invariant checks and the mutation baseline.  It is fast (about
two seconds) but there is no reason to pay for it three times.
"""

from __future__ import annotations

import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
FIXTURES = ROOT / "tests" / "fixtures"
PROFILE = ROOT / "src" / "jdreport" / "platforms" / "jd.yaml"
GOLDEN = FIXTURES / "expected_facts.json"

# Fixture password: test data only.  It lives here and in make_fixture.py.
FIXTURE_PASSWORD = "fixture-pass-2026"
PERIODS = ("P1=2026-09-24:2026-10-23", "P2=2026-10-24:2026-11-23")

if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


def load_profile() -> dict:
    import yaml

    return yaml.safe_load(PROFILE.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Inputs:
    sales: list[Path]
    aftersales: list[Path]
    traffic: list[Path]


def fixture_inputs() -> Inputs:
    sales = sorted(FIXTURES.glob("sales_*.xlsx"))
    aftersales = sorted(FIXTURES.glob("aftersales_*.xlsx"))
    traffic = sorted(FIXTURES.glob("traffic_*.csv"))
    if not sales:
        pytest.skip("fixtures are missing; run tools/make_fixture.py")
    return Inputs(sales=sales, aftersales=aftersales, traffic=traffic)


def run_pipeline(
    out: Path,
    *,
    disable: tuple[str, ...] = (),
    dry_run: bool = False,
    report: bool = True,
    locales: tuple[str, ...] = ("zh-CN", "en-US"),
    stamp: bool = False,
):
    from jdreport.periods import parse_periods
    from jdreport.pipeline import AnalysisRequest, analyze

    inputs = fixture_inputs()
    return analyze(
        AnalysisRequest(
            sales=inputs.sales,
            aftersales=inputs.aftersales,
            traffic=inputs.traffic,
            periods=parse_periods(list(PERIODS)),
            out=out,
            password=FIXTURE_PASSWORD,
            disable=disable,
            dry_run=dry_run,
            report=report,
            locales=locales,
        stamp=stamp,
        )
    )


@pytest.fixture(scope="session")
def inputs() -> Inputs:
    return fixture_inputs()


@pytest.fixture(scope="session")
def baseline(tmp_path_factory) -> object:
    """One full run, written to a throwaway directory."""
    out = tmp_path_factory.mktemp("bundle")
    return run_pipeline(out)


@pytest.fixture(scope="session")
def golden() -> dict:
    import json

    if not GOLDEN.exists():
        pytest.skip("golden facts are missing; run tools/make_golden.py")
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


# --- the UI over HTTP -------------------------------------------------------
# One real server on a free loopback port, shared by the UI tests.
from ui_client import Client  # noqa: E402  (tests/ is on sys.path under pytest)


@pytest.fixture()
def server(tmp_path: Path):
    from jdreport.ui.server import make_server

    httpd = make_server(port=0, upload_root=tmp_path / "uploads")
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd, httpd.server_address[1]
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


@pytest.fixture()
def client(server) -> Client:
    httpd, port = server
    httpd.quiet = True
    return Client(port)
