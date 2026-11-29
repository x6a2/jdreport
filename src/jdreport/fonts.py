"""Where a Chinese-capable font comes from.

Charts draw Chinese labels, and matplotlib's default family has no CJK glyphs:
without this, every chart on a fresh Windows install shows boxes.  Two sources,
in order:

1. ``assets/fonts/*.ttf|*.otf`` -- the font we ship, so the portable build and a
   machine with no Chinese fonts installed still render.  This is the only
   source that is a property of *this repository* rather than of the machine.
2. A system family from :data:`FAMILIES`, registered with matplotlib if needed.

The doctor reports which one is in use; the charts module asks the same
function, so "what the check saw" and "what the report used" cannot drift.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import FONTS_DIR

#: Families that carry Simplified Chinese, best first.  "Microsoft YaHei" ships
#: with every Chinese Windows; "Noto Sans SC" with many Linux images; the rest
#: are older fallbacks.
FAMILIES: tuple[str, ...] = (
    "Noto Sans SC",
    "Microsoft YaHei",
    "Source Han Sans SC",
    "SimHei",
    "PingFang SC",
    "WenQuanYi Zen Hei",
    "DejaVu Sans",
)

#: Weights we accept for a family whose variable instance may be registered at
#: an odd weight (Noto Sans SC here registers at 100, which makes matplotlib
#: fall back to something else and print a warning).
_WEIGHT_RANGE = (300, 500)


def bundled_font() -> Path | None:
    """The first font file we ship, if any."""
    if not FONTS_DIR.exists():
        return None
    for pattern in ("*.ttf", "*.otf", "*.ttc"):
        for path in sorted(FONTS_DIR.glob(pattern)):
            return path
    return None


def _register(path: Path) -> str | None:
    """Register a font file with matplotlib and return its family name."""
    from matplotlib import font_manager

    try:
        font_manager.fontManager.addfont(str(path))
    except Exception:  # noqa: BLE001 - a broken font file must not kill a run
        return None
    try:
        return font_manager.FontProperties(fname=str(path)).get_name()
    except Exception:  # noqa: BLE001
        return None


def _system_family() -> str | None:
    from matplotlib import font_manager

    available = font_manager.fontManager.ttflist
    for family in FAMILIES:
        for entry in available:
            if entry.name == family and _WEIGHT_RANGE[0] <= entry.weight <= _WEIGHT_RANGE[1]:
                return family
    for family in FAMILIES:  # accept any weight rather than fall back to tofu
        if any(entry.name == family for entry in available):
            return family
    return None


def describe() -> dict[str, Any]:
    """Report which font the charts will use, without importing matplotlib if
    the bundled font is present (the fast path matters for ``doctor``)."""
    path = bundled_font()
    if path is not None:
        family = _register(path)
        if family:
            return {"source": "bundled", "family": family, "path": str(path), "ok": True}
        return {"source": "bundled-unreadable", "family": None, "path": str(path), "ok": False}
    family = _system_family()
    return {
        "source": "system" if family else "none",
        "family": family,
        "path": None,
        "ok": family is not None,
    }


def chart_family() -> str:
    """The family name to put first in ``font.sans-serif``."""
    info = describe()
    if info["family"]:
        return str(info["family"])
    return FAMILIES[-1]
