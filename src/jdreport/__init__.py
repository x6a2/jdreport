"""jdreport — local, offline-first analytics for JD store exports."""

from __future__ import annotations

from pathlib import Path

__version__ = "0.1.0"

# Bumped only when facts.json / manifest.json change shape (docs/SCHEMA.md, D-05).
SCHEMA_VERSION = "1.0"

PACKAGE_DIR = Path(__file__).resolve().parent
PLATFORMS_DIR = PACKAGE_DIR / "platforms"
TEMPLATES_DIR = PACKAGE_DIR / "render" / "templates"
I18N_DIR = PACKAGE_DIR / "i18n"
FONTS_DIR = PACKAGE_DIR / "assets" / "fonts"

__all__ = [
    "FONTS_DIR",
    "I18N_DIR",
    "PACKAGE_DIR",
    "PLATFORMS_DIR",
    "SCHEMA_VERSION",
    "TEMPLATES_DIR",
    "__version__",
]
