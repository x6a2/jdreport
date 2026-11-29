"""``jdreport doctor`` -- is this machine able to run the thing it installed?

The checks are deliberately about *this* machine, not about the data: the
pipeline already validates its own input.  What goes wrong on a fresh install is
dull and environment-shaped -- a Python that is too old, a missing wheel, a
font that turns every chart label into boxes, a port already taken, a temp
directory a corporate policy made read-only, a working directory deep enough
that Windows refuses a path.

Each check returns a row: ``id``, ``status`` (``ok`` / ``warn`` / ``fail``),
``detail`` and, when it failed, ``hint`` -- the sentence the user needs.  The
exit code is 0 when nothing *failed*; warnings still exit 0, because a machine
with no Chinese font can still produce a bundle, it just cannot draw it.
"""

from __future__ import annotations

import os
import platform
import socket
import sys
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from typing import Any

from . import SCHEMA_VERSION, __version__

OK = "ok"
WARN = "warn"
FAIL = "fail"

_ORDER = {FAIL: 0, WARN: 1, OK: 2}

#: Core imports: without one of these, `analyze` cannot run at all.
REQUIRED = ("yaml", "pandas", "numpy", "openpyxl", "msoffcrypto", "jinja2", "typer", "pydantic")

#: Needed only for the HTML report.  A CLI user who never renders a report can
#: live without them, so a miss is a warning.
REPORTING = ("matplotlib",)

MIN_PYTHON = (3, 12)

#: Windows refuses paths over 260 characters unless long paths are enabled;
#: our outputs nest a few directories, so warn well before that.
MAX_PATH = 240


@dataclass
class Check:
    id: str
    status: str
    detail: str
    hint: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "status": self.status, "detail": self.detail, "hint": self.hint}


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)

    def add(self, check: Check) -> None:
        self.checks.append(check)

    @property
    def failed(self) -> list[Check]:
        return [c for c in self.checks if c.status == FAIL]

    @property
    def warned(self) -> list[Check]:
        return [c for c in self.checks if c.status == WARN]

    @property
    def ok(self) -> bool:
        return not self.failed

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "tool": "jdreport",
            "tool_version": __version__,
            "schema_version": SCHEMA_VERSION,
            "checks": [c.as_dict() for c in self.checks],
            "failures": [c.id for c in self.failed],
            "warnings": [c.id for c in self.warned],
        }


def _distribution_name(module: str) -> str | None:
    """The installed distribution behind an import name.

    ``msoffcrypto`` comes from ``msoffcrypto-tool`` and ``yaml`` from
    ``PyYAML``; asking metadata for the module name finds neither.
    """
    try:
        mapping = metadata.packages_distributions()
    except Exception:  # pragma: no cover - metadata is always there in practice
        return None
    names = mapping.get(module) or []
    return names[0] if names else None


def _module_version(name: str) -> str | None:
    try:
        module = __import__(name)
    except Exception:
        return None
    version = str(getattr(module, "__version__", "") or "")
    if version:
        return version
    # Some libraries keep the version only in their metadata (msoffcrypto does).
    distribution = _distribution_name(name)
    if distribution:
        try:
            return metadata.version(distribution)
        except Exception:  # pragma: no cover
            return None
    return None


def check_python() -> Check:
    version = sys.version_info
    detail = f"{platform.python_implementation()} {version.major}.{version.minor}.{version.micro}"
    if (version.major, version.minor) < MIN_PYTHON:
        return Check(
            "python",
            FAIL,
            detail,
            f"需要 Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} 或更新；升级 Python，或直接用便携版。",
        )
    return Check("python", OK, detail)


def check_platform() -> Check:
    detail = f"{platform.system()} {platform.release()} · {platform.machine()}"
    return Check("platform", OK, detail)


def check_package() -> Check:
    here = Path(__file__).resolve().parent
    detail = f"jdreport {__version__} (schema {SCHEMA_VERSION}) at {here}"
    return Check("package", OK, detail)


def check_dependencies() -> list[Check]:
    checks: list[Check] = []
    missing = [name for name in REQUIRED if _module_version(name) is None]
    detail = ", ".join(f"{name} {_module_version(name)}" for name in REQUIRED if name not in missing)
    if missing:
        checks.append(
            Check(
                "dependencies",
                FAIL,
                f"缺少 {', '.join(missing)}",
                "pip install -e . 重装依赖；便携版请重新解压，不要只拷贝 exe。",
            )
        )
    else:
        checks.append(Check("dependencies", OK, detail))
    for name in REPORTING:
        version = _module_version(name)
        if version is None:
            checks.append(
                Check(
                    f"dependency.{name}",
                    WARN,
                    "未安装",
                    "报告与图表需要它：pip install -e '.[render]'。",
                )
            )
        else:
            checks.append(Check(f"dependency.{name}", OK, version))
    return checks


def check_profile() -> Check:
    from .mapping.profile import Profile

    try:
        profile = Profile.load()
    except Exception as exc:
        return Check("profile", FAIL, f"{type(exc).__name__}: {exc}", "平台 profile 缺失或损坏。")
    return Check("profile", OK, f"{profile.profile_id} · {profile.platform}")


def check_fonts() -> Check:
    from . import fonts

    info = fonts.describe()
    if info["ok"] and info["source"] == "bundled":
        return Check("fonts", OK, f"内置字体 {info['family']}（{Path(info['path']).name}）")
    if info["ok"]:
        return Check(
            "fonts",
            WARN,
            f"使用系统字体 {info['family']}",
            "换一台没有该字体的机器，图表中文会变方框；便携版自带字体，安装版可把字体放进 assets/fonts/。",
        )
    return Check(
        "fonts",
        FAIL,
        "没有可用的中文字体",
        "图表中文会变成方框：安装 Microsoft YaHei 或把 Noto Sans SC 放进 assets/fonts/。",
    )


def check_port(port: int = 8765) -> Check:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return Check(
                "port",
                WARN,
                f"127.0.0.1:{port} 被占用",
                f"界面换一个端口：jdreport serve --port {port + 1}",
            )
    return Check("port", OK, f"127.0.0.1:{port} 可绑定")


def check_tempdir() -> Check:
    directory = Path(tempfile.gettempdir())
    probe = directory / f"jdreport-doctor-{os.getpid()}.tmp"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return Check("tempdir", FAIL, f"{directory} 不可写（{exc.__class__.__name__}）", "设置 TEMP 指向可写目录。")
    return Check("tempdir", OK, str(directory))


def check_cwd(directory: Path | None = None) -> Check:
    here = (directory or Path.cwd()).resolve()
    length = len(str(here))
    if length > MAX_PATH:
        return Check(
            "path",
            FAIL,
            f"当前目录 {length} 个字符",
            "Windows 默认 260 字符上限：把项目放到更短的路径（例如 D:\\jdreport）再跑。",
        )
    if length > MAX_PATH - 40:
        return Check("path", WARN, f"当前目录 {length} 个字符", "接近 Windows 路径上限，输出目录建议放在更短的位置。")
    return Check("path", OK, f"{length} 个字符")


def check_encoding() -> Check:
    encoding = (sys.stdout.encoding or "").lower()
    if encoding.replace("-", "") in ("utf8", "utf8mb4"):
        return Check("stdout", OK, encoding)
    return Check(
        "stdout",
        WARN,
        f"控制台编码 {encoding or '未知'}",
        "中文可能显示为乱码：在 cmd 里执行 chcp 65001，或用 Windows Terminal。",
    )


def check_timezone() -> Check:
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo("Asia/Shanghai")
    except Exception as exc:
        return Check(
            "timezone",
            WARN,
            f"时区数据不可用（{exc.__class__.__name__}）",
            "大促日历按 Asia/Shanghai 计算；安装 tzdata：pip install tzdata。",
        )
    return Check("timezone", OK, "Asia/Shanghai")


#: Run in this order.  The two parameterised checks (``port``, ``path``) are
#: called separately so the flags reach them.
CHECKS: tuple[Callable[..., Any], ...] = (
    check_python,
    check_platform,
    check_package,
    check_dependencies,
    check_profile,
    check_fonts,
    check_tempdir,
    check_encoding,
    check_timezone,
)


def run(port: int = 8765, directory: Path | None = None) -> Report:
    report = Report()
    for function in CHECKS:
        result = function()
        if isinstance(result, list):
            for item in result:
                report.add(item)
        else:
            report.add(result)
    report.add(check_port(port))
    report.add(check_cwd(directory))
    return report


def lines(report: Report) -> Iterable[str]:
    """Human output: one line per check, worst first, then a summary."""
    mark = {OK: "ok  ", WARN: "warn", FAIL: "FAIL"}
    for check in sorted(report.checks, key=lambda c: (_ORDER[c.status], c.id)):
        yield f"{mark[check.status]}  {check.id:<24} {check.detail}"
        if check.hint and check.status != OK:
            yield f"      {'':<24} → {check.hint}"
