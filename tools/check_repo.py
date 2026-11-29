"""Repository red lines (HANDOFF §12), enforced locally because there is no CI yet.

Three rules, all cheap:

1. **No data files.** A repository full of CSVs is a repository that gets mistaken
   for a dataset. Real exports live in ``data/`` (gitignored); the only committed
   tabular files are the synthetic fixtures, and they are binary or tiny.
2. **No large blobs.** Nothing over 2 MiB — the fixture universe must stay small
   enough to clone without thinking.
3. **No PII.** Phone numbers and ID-card numbers must not appear anywhere in the
   tree. This is the same shape of check as the bundle scan, applied to the repo.

Run directly (``python tools/check_repo.py``) or through ``pytest``.
"""

from __future__ import annotations

import contextlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA_SUFFIXES = {".csv", ".tsv", ".json", ".parquet", ".xlsx", ".xls", ".db", ".sqlite"}
TEXT_SUFFIXES = {".py", ".md", ".yaml", ".yml", ".json", ".csv", ".tsv", ".txt", ".toml", ".cfg", ".html", ".j2"}
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "out", "data", "bundle", "build", "dist", ".pipdl", ".pytest_cache", ".ruff_cache"}
FIXTURE_DIR = ROOT / "tests" / "fixtures"

MAX_BYTES = 2 * 1024 * 1024
# A font is not a fixture.  The bundled Noto Sans SC subset is ~7 MB and exists
# so charts do not turn into boxes on a machine with no Chinese font — the one
# artifact whose size is a feature, not an accident.
FONT_SUFFIXES = {".ttf", ".otf", ".ttc"}
MAX_FONT_BYTES = 12 * 1024 * 1024
MAX_DATA_LINES = 50
# tests/fixtures/expected_facts.json is the golden: a generated snapshot that §10.1
# explicitly asks us to commit, and tests/fixtures/fixture_manifest.json is the
# fixture's own inventory (paths, sizes, hashes).  Both are test oracles, not datasets.
ALLOWED_LARGE_JSON = {
    FIXTURE_DIR / "expected_facts.json",
    FIXTURE_DIR / "fixture_manifest.json",
}
# examples/bundle/ is the interface documentation: the handoff asks for a full
# sample so a reader can see facts.json, manifest.json and the report without
# running anything.  It is generated from the fixture, carries no customer data,
# and every file is under MAX_BYTES, so the line rule is the only one it needs
# an exemption from.
EXAMPLE_DIR = ROOT / "examples"
# HANDOFF §12: the repository must not name a real brand or store.  The list is the
# same one the fixture generator refuses to emit; the generator itself has to name
# them to refuse them, so it is the single allowed file.
BRAND_DENYLIST = (
    "小米",
    "华为",
    "美的",
    "海尔",
    "沁园",
    "安吉尔",
    "飞利浦",
    "史密斯",
    "格力",
    "碧然德",
    "京东自营",
     "3M",
)
BRAND_ALLOWED = {
    ROOT / "tools" / "make_fixture.py",  # must name them in order to refuse them
    ROOT / "tools" / "check_repo.py",  # this list
}
PII_PATTERNS = {
    "phone": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "id_card": re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
}


def _skipped(relative: Path) -> bool:
    return any(part in SKIP_DIRS or part.startswith("pytest-of-") for part in relative.parts)


def tracked_files() -> list[Path]:
    """Files git would commit, including staged and untracked-but-not-ignored
    ones -- otherwise a 20 MB blob can sit in the tree unchecked until someone
    stages it.  Falls back to a walk before ``git init``."""
    try:
        output = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=ROOT,
            capture_output=True,
            check=True,
            text=True,
        ).stdout
        # A file deleted from the working tree but still in the index (a staged
        # deletion, or one made a moment ago) is not something to check.
        names = [name for name in output.split("\0") if name]
        existing = [ROOT / name for name in names if (ROOT / name).exists()]
        if existing:
            return existing
    except (OSError, subprocess.CalledProcessError):
        pass
    found: list[Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if _skipped(path.relative_to(ROOT)):
            continue
        found.append(path)
    return found


def _is_exempt(path: Path) -> bool:
    if path in ALLOWED_LARGE_JSON:
        return True
    try:
        path.relative_to(EXAMPLE_DIR)
    except ValueError:
        return False
    return True


def check_data_files(files: list[Path]) -> list[str]:
    problems: list[str] = []
    for path in files:
        if path.suffix.lower() not in DATA_SUFFIXES or _is_exempt(path):
            continue
        if path.suffix.lower() in {".xlsx", ".xls", ".parquet", ".db", ".sqlite"}:
            continue  # binary: counted by the size rule, not by lines
        if path.stat().st_size > MAX_BYTES:
            continue  # the size rule reports this one
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").count("\n")
        except OSError:
            continue
        if lines > MAX_DATA_LINES:
            problems.append(f"{path.relative_to(ROOT)}: {lines} lines of data in the repo")
    return problems


def check_sizes(files: list[Path]) -> list[str]:
    problems: list[str] = []
    for path in files:
        if _is_exempt(path):
            continue
        size = path.stat().st_size
        suffix = path.suffix.lower()
        if suffix in FONT_SUFFIXES:
            if size > MAX_FONT_BYTES:
                problems.append(f"{path.relative_to(ROOT)}: {size} bytes (> {MAX_FONT_BYTES})")
            continue
        if size > MAX_BYTES:
            problems.append(f"{path.relative_to(ROOT)}: {size} bytes (> {MAX_BYTES})")
    return problems


def check_sensitive_words(files: list[Path]) -> list[str]:
    """No real brand or store name may appear in a tracked file."""
    problems: list[str] = []
    for path in files:
        if path in BRAND_ALLOWED or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line_no, line in enumerate(text.splitlines(), start=1):
            for word in BRAND_DENYLIST:
                if word in line:
                    problems.append(f"{path.relative_to(ROOT)}:{line_no}: real brand {word!r}")
    return problems


def check_pii(files: list[Path]) -> list[str]:
    problems: list[str] = []
    for path in files:
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for name, pattern in PII_PATTERNS.items():
            match = pattern.search(text)
            if match:
                problems.append(f"{path.relative_to(ROOT)}: {name} pattern {match.group(0)!r}")
    return problems


def run() -> list[str]:
    files = tracked_files()
    return (
        check_data_files(files)
        + check_sizes(files)
        + check_sensitive_words(files)
        + check_pii(files)
    )


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, OSError, ValueError):
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    problems = run()
    for problem in problems:
        print(f"[fail] {problem}")
    if problems:
        return 1
    print(f"repo checks passed ({len(tracked_files())} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
