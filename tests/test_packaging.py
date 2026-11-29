"""The package must not import something the metadata does not install.

A dependency that lives only in an extra works on the machine where the extra
was installed and dies on a clean one -- that is how CI found Jinja2 missing
from the core set while every local test was green.  These tests read what the
package imports and what ``pyproject.toml`` promises, and compare.
"""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

#: import name -> distribution that provides it.  Only the ones that differ.
DISTRIBUTION_OF = {
    "yaml": "PyYAML",
    "PIL": "pillow",
    "jinja2": "Jinja2",
    "fontTools": "fonttools",
    "msoffcrypto": "msoffcrypto-tool",
    "dateutil": "python-dateutil",
    "markdown_it": "markdown-it-py",
    "markupsafe": "MarkupSafe",
    "typing_extensions": "typing-extensions",
    "pydantic_core": "pydantic-core",
    "et_xmlfile": "et-xmlfile",
    "charset_normalizer": "charset-normalizer",
}

#: modules the standard library provides (checked by absence from site-packages
#: would be fragile, so keep the small set the package actually imports)
THIRD_PARTY_HINT = {
    "pandas",
    "numpy",
    "matplotlib",
    "openpyxl",
    "xlrd",
    "chardet",
    "msoffcrypto",
    "pydantic",
    "typer",
    "yaml",
    "jinja2",
    "PIL",
    "fontTools",
}


def _imported_roots() -> set[str]:
    roots: set[str] = set()
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                roots.add(node.module.split(".")[0])
    return roots


def _declared() -> dict[str, set[str]]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    groups = {"core": set(project.get("dependencies") or [])}
    for extra, items in (project.get("optional-dependencies") or {}).items():
        groups[extra] = set(items)
    return groups


def _distribution(name: str) -> str:
    return DISTRIBUTION_OF.get(name, name)


def test_every_third_party_import_is_declared():
    imported = {name for name in _imported_roots() if name in THIRD_PARTY_HINT}
    groups = _declared()
    declared = {
        requirement.split(">")[0].split("=")[0].split("<")[0].strip().lower()
        for items in groups.values()
        for requirement in items
    }
    missing = sorted(name for name in imported if _distribution(name).lower() not in declared)
    assert not missing, f"imported but not declared in pyproject: {missing}"


def test_the_report_and_ui_need_no_extra():
    """Jinja2 renders the report and serves the UI, so it is a core dependency.

    `render` is allowed to be charts-only: `--no-report` still produces facts.
    """
    groups = _declared()
    core = {item.split(">")[0].split("=")[0].split("<")[0].strip().lower() for item in groups["core"]}
    assert "jinja2" in core
    assert groups["render"] == {"matplotlib>=3.8"}, groups["render"]
