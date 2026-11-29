"""Build `jdreport-portable-win64.zip`: unzip, double-click 启动.bat, no install.

The shape follows HANDOFF §9.3: a *directory* (never onefile), a real CPython
inside it, and a launcher.  It is not a Nuitka freeze -- this machine has no C
toolchain and no network for one -- so the portable build is the other honest
option: a plain CPython 3.12 with only the packages jdreport imports, plus the
package itself on ``PYTHONPATH``.

That choice has a consequence worth stating: the build is only as portable as
the CPython snapshot it copies, and it is only as small as the dependency set we
can enumerate.  ``--verify`` therefore *runs* the result -- ``version``, then
``doctor`` -- from the built directory before the zip is written, because a
portable build that starts on the build machine and nowhere else is the failure
mode this script exists to catch.

Usage::

    python tools/build_portable.py            # build + verify + zip
    python tools/build_portable.py --no-zip   # leave the directory for poking
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
NAME = "jdreport-portable-win64"

#: Import roots to copy, in dependency order.  Transitive imports that live in
#: their own distribution have to be listed: copying `pandas` alone leaves
#: `dateutil` and `tzdata` behind, and the failure only appears on a clean box.
ROOTS = [
    "numpy",
    "pandas",
    "dateutil",
    "pytz",
    "tzdata",
    "six",
    "packaging",
    "pyparsing",
    "cycler",
    "contourpy",
    "kiwisolver",
    "PIL",
    "fontTools",
    "openpyxl",
    "et_xmlfile",
    "msoffcrypto",
    "olefile",
    "cryptography",
    "cffi",
    "pycparser",
    "jinja2",
    "markupsafe",
    "typer",
    "click",
    "shellingham",
    "rich",
    "markdown_it",
    "mdurl",
    "pygments",
    "typing_extensions",
    "typing_inspection",
    "annotated_types",
    "pydantic",
    "pydantic_core",
    "yaml",
    "charset_normalizer",
    "chardet",
    "xlrd",
    "matplotlib",
]

#: Interpreter pieces that a `python.exe` needs next to itself.  ``include`` and
#: ``libs`` are for building extensions; nothing here compiles.
CORE_FILES = [
    "python.exe",
    "pythonw.exe",
    "python3.dll",
    "python312.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
]

#: Stdlib directories nobody in this tool opens, and the two extensions that
#: only Tk uses.  Removing them is most of the size headroom.
DROP_LIB = {"test", "idlelib", "turtledemo", "ensurepip", "lib2to3", "tkinter", "site-packages", "dist-packages"}
DROP_DLL_PREFIX = ("tcl", "tk", "_tkinter")

#: ASCII only, on purpose.  A batch file with Chinese in it is read in the console
#: code page, and ``chcp`` in the middle of one makes cmd re-read the file at a
#: stale byte offset and start executing fragments.  Python prints the Chinese
#: banner itself, through the Windows console API, which needs no code page.
LAUNCHER = """@echo off
rem jdreport portable -- no installation, no network, nothing leaves this machine.
setlocal
set "ROOT=%~dp0"
set "PYTHONHOME=%ROOT%python"
set "PYTHONPATH=%ROOT%app"
set "PYTHONNOUSERSITE=1"
"%ROOT%python\\python.exe" -m jdreport serve %*
if errorlevel 1 pause
"""

CLI_LAUNCHER = """@echo off
rem Command line: jdreport analyze --sales ... --out bundle
setlocal
set "ROOT=%~dp0"
set "PYTHONHOME=%ROOT%python"
set "PYTHONPATH=%ROOT%app"
set "PYTHONNOUSERSITE=1"
"%ROOT%python\\python.exe" -m jdreport %*
"""

README = """jdreport 便携版
=================

双击 启动.bat 打开本地界面（只绑定 127.0.0.1，不上传任何东西）。
用 命令行.bat 跑分析，参数和 README 里的 `jdreport analyze` 一样。

第一次启动会慢几秒（Python 要写字节码缓存）。
不要把整个目录放进 C:\\Program Files —— 那里不允许写缓存和输出。

数据不会离开这台电脑：
- 界面只监听 127.0.0.1，并用 Host 头挡住 DNS 重绑定
- 文件密码只在内存里，不落盘、不进日志
- 产物在你自己指定的输出目录里（默认 bundle/）

自检：命令行.bat doctor
版本：命令行.bat version
"""


def _base_prefix() -> Path:
    """The interpreter that is running this script, not the venv in front of it."""
    return Path(sys.base_prefix).resolve()


def _copy_core(target: Path) -> list[str]:
    base = _base_prefix()
    copied: list[str] = []
    for name in CORE_FILES:
        source = base / name
        if source.exists():
            shutil.copy2(source, target / name)
            copied.append(name)

    dll_dir = target / "DLLs"
    dll_dir.mkdir(exist_ok=True)
    for source in sorted((base / "DLLs").glob("*.dll")):
        if source.name.lower().startswith(DROP_DLL_PREFIX):
            continue
        shutil.copy2(source, dll_dir / source.name)
        copied.append(f"DLLs/{source.name}")
    for source in sorted((base / "DLLs").glob("*.pyd")):
        if source.name.lower().startswith("_tkinter"):
            continue
        shutil.copy2(source, dll_dir / source.name)

    shutil.copy2(base / "LICENSE.txt", target / "LICENSE-python.txt")
    return copied


def _copy_stdlib(target: Path) -> None:
    base = _base_prefix()
    lib_target = target / "Lib"
    lib_target.mkdir(exist_ok=True)
    for entry in sorted((base / "Lib").iterdir()):
        if entry.name in DROP_LIB:
            continue
        if entry.name == "__pycache__":
            continue
        destination = lib_target / entry.name
        if entry.is_dir():
            shutil.copytree(entry, destination, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            shutil.copy2(entry, destination)


def _distributions_for(roots: list[str]) -> list[str]:
    """Resolve the import roots to distribution names plus their dependency closure.

    Hand-maintaining a list of transitive imports is how you build a portable zip
    that fails on the user's machine with ``ModuleNotFoundError: annotated_doc``.
    The metadata already says what depends on what, so ask it.
    """
    from importlib.metadata import (
        PackageNotFoundError,
        distribution,
        packages_distributions,
        requires,
    )

    by_module = packages_distributions()
    pending: list[str] = []
    for root in roots:
        for name in by_module.get(root, []):
            pending.append(name)

    resolved: dict[str, str] = {}
    while pending:
        name = pending.pop()
        key = name.lower().replace("-", "_").replace(".", "_")
        if key in resolved:
            continue
        try:
            dist = distribution(name)
        except PackageNotFoundError:
            continue
        resolved[key] = dist.metadata["Name"] or name
        for requirement in requires(dist.metadata["Name"]) or []:
            marker = requirement.partition(";")[2]
            if "extra" in marker:  # optional feature, not a runtime import
                continue
            dependency = requirement.split(";")[0].strip()
            for separator in ("[", " ", "<", ">", "=", "!", "~", "("):
                dependency = dependency.split(separator)[0]
            if dependency:
                pending.append(dependency)
    return sorted(resolved.values(), key=str.lower)


def _copy_distribution(dist_name: str, site_target: Path) -> list[str]:
    """Copy exactly the files a distribution owns, per its RECORD."""
    from importlib.metadata import distribution

    dist = distribution(dist_name)
    copied: list[str] = []
    for item in dist.files or []:
        source = Path(dist.locate_file(item))
        if not source.exists() or not source.is_file():
            continue
        parts = Path(str(item)).parts
        if "__pycache__" in parts or source.suffix == ".pyc":
            continue
        relative = Path(*parts)
        destination = site_target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        copied.append(str(relative))
    return copied


def _module_paths(name: str) -> list[Path]:
    import importlib.util

    spec = importlib.util.find_spec(name)
    if spec is None:
        return []
    paths: list[Path] = []
    if spec.submodule_search_locations:
        paths.extend(Path(p) for p in spec.submodule_search_locations)
    elif spec.origin and spec.origin.endswith(".py"):
        paths.append(Path(spec.origin))
    return [p for p in paths if p.exists()]


def _dist_info(name: str) -> list[Path]:
    """The .dist-info directory of the distribution that provides `name`."""
    from importlib.metadata import distribution, packages_distributions

    dist_names = packages_distributions().get(name) or []
    found: list[Path] = []
    for dist_name in dist_names:
        try:
            dist = distribution(dist_name)
        except Exception:
            continue
        for item in dist.files or []:
            parts = Path(str(item)).parts
            if parts and parts[0].endswith(".dist-info"):
                candidate = Path(dist.locate_file(parts[0]))
                if candidate.exists() and candidate not in found:
                    found.append(candidate)
                break
    return found


def _copy_packages(site_target: Path) -> list[str]:
    packages = _distributions_for(ROOTS)
    copied: list[str] = []
    for dist_name in packages:
        copied.extend(_copy_distribution(dist_name, site_target))
    # A module with no distribution of its own (vendored shim) still has to ship.
    for root in ROOTS:
        if (site_target / root).exists() or (site_target / f"{root}.py").exists():
            continue
        for path in _module_paths(root):
            destination = site_target / path.name
            if path.is_dir():
                shutil.copytree(path, destination, ignore=shutil.ignore_patterns("__pycache__", "tests", "test"))
            else:
                shutil.copy2(path, destination)
    return packages


def _copy_app(app_target: Path) -> None:
    package = ROOT / "src" / "jdreport"
    shutil.copytree(
        package,
        app_target / "jdreport",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )


def _prune(target: Path) -> int:
    """Remove bytecode caches that the copy brought in; returns bytes freed."""
    freed = 0
    for path in list(target.rglob("__pycache__")):
        for file in path.glob("*"):
            freed += file.stat().st_size
        shutil.rmtree(path, ignore_errors=True)
    return freed


def _tree_size(target: Path) -> tuple[int, int]:
    files = [p for p in target.rglob("*") if p.is_file()]
    return len(files), sum(p.stat().st_size for p in files)


def _verify(target: Path) -> dict[str, str]:
    python = target / "python" / "python.exe"
    environment = {
        **os.environ,
        "PYTHONHOME": str(target / "python"),
        "PYTHONPATH": str(target / "app"),
        "PYTHONNOUSERSITE": "1",
    }
    results: dict[str, str] = {}
    for label, args in (("version", ["-m", "jdreport", "version"]), ("doctor", ["-m", "jdreport", "doctor", "--json"])):
        run = subprocess.run(
            [str(python), *args],
            cwd=str(target),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=300,
            env=environment,
        )
        if run.returncode != 0:
            raise SystemExit(f"portable build fails `{label}`:\n{run.stdout}\n{run.stderr}")
        results[label] = run.stdout
    payload = json.loads(results["doctor"])
    if not payload.get("ok"):
        raise SystemExit(f"portable build is not healthy: {payload.get('failures')}")
    return results


def _zip(target: Path, archive: Path) -> Path:
    archive.parent.mkdir(parents=True, exist_ok=True)
    if archive.exists():
        archive.unlink()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(target.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(target.parent)
            info = zipfile.ZipInfo(str(relative).replace(os.sep, "/"), date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, path.read_bytes())
    return archive


def build(skip_zip: bool = False, keep: bool = False) -> dict[str, object]:
    from jdreport import __version__

    target = DIST / NAME
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    (target / "python").mkdir()
    (target / "app").mkdir()

    _copy_core(target / "python")
    _copy_stdlib(target / "python")
    site_target = target / "python" / "Lib" / "site-packages"
    site_target.mkdir(parents=True, exist_ok=True)
    packages = _copy_packages(site_target)
    _copy_app(target / "app")
    freed = _prune(target)

    (target / "启动.bat").write_text(LAUNCHER, encoding="utf-8", newline="\r\n")
    (target / "命令行.bat").write_text(CLI_LAUNCHER, encoding="utf-8", newline="\r\n")
    (target / "README.txt").write_text(README, encoding="utf-8", newline="\r\n")
    shutil.copy2(ROOT / "LICENSE", target / "LICENSE")
    font_license = ROOT / "src" / "jdreport" / "assets" / "fonts" / "OFL.txt"
    if font_license.exists():
        shutil.copy2(font_license, target / "LICENSE-font.txt")

    verified = _verify(target)
    doctor_payload = json.loads(verified["doctor"])
    files, size = _tree_size(target)
    manifest = {
        "name": NAME,
        "tool_version": __version__,
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "packages": sorted(set(packages), key=str.lower),
        "files": files,
        "bytes": size,
        "pruned_bytes": freed,
        "verified": {
            "version": verified["version"].strip().splitlines(),
            "doctor_ok": doctor_payload.get("ok"),
            "doctor_checks": len(doctor_payload.get("checks") or []),
            "doctor_warnings": doctor_payload.get("warnings"),
        },
    }
    (target / "portable.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    archive: Path | None = None
    if not skip_zip:
        archive = _zip(target, DIST / f"{NAME}.zip")
        manifest["archive"] = str(archive.relative_to(ROOT)).replace("\\", "/")
        manifest["archive_bytes"] = archive.stat().st_size
    # The copy inside the archive cannot know its own name/size (it is written
    # before the zip exists), so the build record lives next to the zip.
    (DIST / "portable-build.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-zip", action="store_true", help="只产出目录，不打 zip")
    parser.add_argument("--open", action="store_true", help="构建后打开产物目录")
    args = parser.parse_args()

    manifest = build(skip_zip=args.no_zip)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(f"\nportable build: {manifest['files']} files, {manifest['bytes'] / 1048576:.0f} MB")
    if "archive" in manifest:
        print(f"archive: {manifest['archive']} ({manifest['archive_bytes'] / 1048576:.0f} MB)")
    if args.open:
        subprocess.run(["explorer", str(DIST)], check=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
