"""Command line entry point.

`analyze` runs the whole pipeline and writes a bundle.  Its exit codes are part
of its contract, because CI and the golden test depend on them:

* ``0`` -- bundle written, every invariant holds, nothing blocking fired
* ``1`` -- the run completed but the output is not trustworthy (failed
  invariant, blocking check, or a PII hit in the bundle)
* ``2`` -- the input could not be processed (missing file, unreadable sheet,
  unknown period syntax)

`serve` starts the local UI (see ``jdreport.ui.server``); `doctor` (M4) is
declared so `--help` documents the surface it will fill in.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import sys
from pathlib import Path

import typer

from . import SCHEMA_VERSION, __version__

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Local JD store analytics: exports in, reproducible facts bundle out.",
)

_M4 = "not implemented yet — planned for M4 (doctor / portability checks)"


def _utf8_streams() -> None:
    """Make Chinese help and messages survive a cp936 console.

    Python on Windows defaults to the ANSI code page, so a UTF-8 terminal shows
    the option table as mojibake.  Reconfiguring is safe on every Python 3.7+
    stream and a no-op where it is not supported.
    """
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, OSError, ValueError):
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]


_utf8_streams()


@app.command()
def version() -> None:
    """Print tool, schema and interpreter versions (one `key=value` per line)."""
    typer.echo(f"jdreport={__version__}")
    typer.echo(f"schema_version={SCHEMA_VERSION}")
    typer.echo(f"python={platform.python_version()}")


@app.command()
def analyze(
    sales: list[Path] = typer.Option(
        ...,
        "--sales",
        help="销售/订单明细文件；两个期间就重复两次（可加密）",
        exists=True,
        dir_okay=False,
    ),
    aftersales: list[Path] = typer.Option(
        [], "--aftersales", help="售后明细文件；缺省则售后章节输出 null + reason"
    ),
    traffic: list[Path] = typer.Option([], "--traffic", help="流量日报（可选，CSV/XLSX）"),
    period: list[str] = typer.Option(
        [],
        "--period",
        help='窗口定义，形如 "P1=2026-09-24:2026-10-23"，按给定顺序排列；缺省取自文件名',
    ),
    profile: Path | None = typer.Option(None, "--profile", help="平台格式 profile（缺省用内置 jd.yaml）"),
    out: Path = typer.Option(Path("bundle"), "--out", help="bundle 输出目录"),
    locale: list[str] = typer.Option(
        ["zh-CN"],
        "--locale",
        help="报告语言，可重复：zh-CN | en-US | all（每种语言各出一份 HTML）",
    ),
    report: bool = typer.Option(
        True, "--report/--no-report", help="生成图表、HTML 报告、brief.md、appendix.xlsx 与 zip"
    ),
    disable: list[str] = typer.Option(
        [], "--disable", help="禁用一个检查规则（仅测试/排障用），如 trap.numeric_with_text"
    ),
    password_env: str = typer.Option(
        "JDREPORT_PASSWORD",
        "--password-env",
        help="加密文件密码所在的环境变量名（密码本身从不落盘）",
    ),
    stamp: bool = typer.Option(
        False,
        "--stamp",
        help="在 bundle 与报告页脚写入生成时间（默认不写，两次同数据运行逐字节相同，便于 diff）",
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="只跑到 metrics + invariants，不写 bundle"),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="只打印摘要与错误"),
) -> None:
    """Run the pipeline and write `bundle/` (facts.json, qa_flags.md, manifest.json)."""
    from .periods import parse_periods
    from .pipeline import AnalysisRequest, PipelineError, PrivacyViolation
    from .pipeline import analyze as run_analysis

    try:
        windows = parse_periods(period)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    from .render.report import LOCALES

    requested = [value for value in locale if value and value != "all"]
    locales: tuple[str, ...] = LOCALES if (not requested or "all" in locale) else tuple(dict.fromkeys(requested))
    unknown = [value for value in locales if value not in LOCALES]
    if unknown:
        typer.echo(f"error: unknown locale {', '.join(unknown)}; expected one of {', '.join(LOCALES)}", err=True)
        raise typer.Exit(code=2)

    request = AnalysisRequest(
        sales=sales,
        aftersales=aftersales,
        traffic=traffic,
        periods=windows,
        profile_path=profile,
        out=out,
        locale=locales[0],
        locales=locales,
        disable=tuple(disable),
        password=os.environ.get(password_env) or None,
        stamp=stamp,
        dry_run=dry_run,
        report=report,
    )

    try:
        result = run_analysis(request)
    except PrivacyViolation as exc:
        typer.echo(f"blocked: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    except PipelineError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    summary = result.summary
    if not quiet:
        typer.echo(f"periods  {', '.join(p['id'] for p in result.facts['periods'])}")
        for period_id, bundle in result.facts["metrics"].items():
            sales_block = bundle.get("sales") or {}
            typer.echo(
                f"{period_id}       gmv={_num(sales_block.get('gmv'))} "
                f"orders={sales_block.get('orders')} "
                f"aov={_num(sales_block.get('aov'))} "
                f"buyers={sales_block.get('buyers')}"
            )
        counts = summary["checks"]
        typer.echo(f"checks   {counts.get('block', 0)} block / {counts.get('warn', 0)} warn / {counts.get('info', 0)} info")
        typer.echo(f"invariants {summary['invariants'] - len(summary['invariants_failed'])}/{summary['invariants']} ok")
        if result.charts:
            typer.echo(f"charts   {len(result.charts)}")
        if result.reports:
            typer.echo(f"reports  {', '.join(path.name for path in result.reports)}")
        if result.out:
            typer.echo(f"bundle   {result.out}")
        if result.archive:
            typer.echo(f"archive  {result.archive}")
    else:
        counts = summary["checks"]
        typer.echo(
            f"{counts_line(summary)} invariants={summary['invariants'] - len(summary['invariants_failed'])}/{summary['invariants']}"
        )

    for item in result.invariants:
        if not item.ok:
            typer.echo(f"FAILED {item.id}: {item.detail}", err=True)
    for check in result.checks:
        if check.blocks:
            typer.echo(f"BLOCKED {check.id}: {check.message}", err=True)

    if summary["invariants_failed"] or summary["blocked"]:
        raise typer.Exit(code=1)


def counts_line(summary: dict) -> str:
    counts = summary["checks"]
    return f"checks block={counts.get('block', 0)} warn={counts.get('warn', 0)} info={counts.get('info', 0)}"


def _num(value: object) -> str:
    if isinstance(value, (int, float)):
        return f"{value:,.2f}"
    return "null"


@app.command()
def peek(
    paths: list[Path] = typer.Argument(..., help="一个或多个导出文件（目录也可以，会展开一层）"),
    slot: str = typer.Option("sales", "--slot", help="按哪个槽位读：sales | aftersales | traffic"),
    header_row: int | None = typer.Option(None, "--header-row", help="手动指定表头行号（1 起）"),
    profile: Path | None = typer.Option(None, "--profile", help="平台格式 profile（缺省用内置 jd.yaml）"),
    password_env: str = typer.Option(
        "JDREPORT_PASSWORD", "--password-env", help="从这个环境变量读加密文件的密码（不落盘、不进日志）"
    ),
    preview_rows: int = typer.Option(3, "--rows", help="预览前几行"),
    json_out: bool = typer.Option(False, "--json", help="输出机器可读的 JSON"),
) -> None:
    """Say what one export actually contains: sheet, header row, columns, fill rates.

    Read-only. Nothing is written and the password stays in this process.
    """
    from . import peek as peek_mod
    from .mapping.profile import Profile

    password = os.environ.get(password_env) or None
    try:
        prof = Profile.load(profile)
    except Exception as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    if slot not in ("sales", "aftersales", "traffic"):
        typer.echo(f"error: unknown slot {slot!r}; use sales, aftersales or traffic", err=True)
        raise typer.Exit(code=2)

    files = peek_mod.iter_paths(paths)
    if not files:
        typer.echo("error: nothing to read", err=True)
        raise typer.Exit(code=2)
    results = [
        peek_mod.describe(
            path,
            slot=slot,
            profile=prof,
            header_row=header_row,
            password=password,
            preview_rows=preview_rows,
        )
        for path in files
    ]
    if json_out:
        typer.echo(peek_mod.format_json(results))
    else:
        typer.echo(peek_mod.format_text(results))
    if any(not r.ok for r in results):
        raise typer.Exit(code=2)


@app.command()
def serve(
    port: int = typer.Option(8765, "--port", help="监听端口（只绑 127.0.0.1）"),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="启动后打开浏览器"),
) -> None:
    """Start the local UI. It binds 127.0.0.1 only and never uploads anything."""
    from .ui.server import serve as serve_ui

    try:
        serve_ui(port=port, open_browser=open_browser)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc


@app.command()
def doctor(
    json_out: bool = typer.Option(False, "--json", help="输出机器可读的 JSON（便携包与 CI 用）"),
    port: int = typer.Option(8765, "--port", help="要检查是否可绑定的端口"),
    directory: Path | None = typer.Option(None, "--dir", help="检查这个目录的路径长度（默认当前目录）"),
) -> None:
    """Check that this machine can run jdreport: Python, dependencies, fonts, port, temp dir, path."""
    from . import doctor as doctor_mod

    report = doctor_mod.run(port=port, directory=directory)
    if json_out:
        typer.echo(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
    else:
        for line in doctor_mod.lines(report):
            typer.echo(line)
        failed = len(report.failed)
        warned = len(report.warned)
        typer.echo("")
        typer.echo(
            f"{len(report.checks)} 项检查：{failed} 个失败、{warned} 个警告"
            + ("" if failed else "，这台机器可以跑")
        )
    if report.failed:
        raise typer.Exit(code=1)
