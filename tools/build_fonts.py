"""Build the Chinese font subset that ships inside ``assets/fonts``.

Why a subset at all: the full Noto Sans SC variable font is ~17.7 MB, and the
portable zip is already the largest thing we hand out.  Why *this* subset: chart
labels mix Latin and digits (``P1``, ``126,587.60``) with arbitrary Chinese from
the user's own SKU names and after-sales reasons, so the subset has to cover the
whole basic CJK ideograph block -- cutting it to the glyphs of our own templates
would render a customer's product name as boxes, which is exactly the failure
this file exists to prevent.

Run from the repository root::

    python tools/build_fonts.py --source C:/Windows/Fonts/NotoSansSC-VF.ttf

The output is deterministic for a given source font and fontTools version; the
manifest records both, and the test suite checks the font is present and can be
loaded by matplotlib.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src" / "jdreport" / "assets" / "fonts" / "NotoSansSC-Regular-subset.ttf"
MANIFEST = ROOT / "src" / "jdreport" / "assets" / "fonts" / "FONT.md"
WEIGHT = 400

#: Latin, punctuation, CJK punctuation, the whole basic ideograph block, and
#: fullwidth forms (（）【】 etc. appear in real exports).
UNICODES = [
    (0x0020, 0x007E),
    (0x00A0, 0x00FF),
    (0x2000, 0x206F),
    (0x2190, 0x2193),
    (0x25A0, 0x25CF),
    (0x3000, 0x303F),
    (0x4E00, 0x9FFF),
    (0xFF00, 0xFFEF),
]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build(source: Path, out: Path = OUT) -> dict[str, object]:
    from fontTools import subset
    from fontTools.ttLib import TTFont
    from fontTools.varLib.instancer import instantiateVariableFont

    if not source.exists():
        raise SystemExit(f"source font not found: {source}")

    font = TTFont(str(source))
    if "fvar" in font:
        # A variable font registers at one weight in matplotlib and the rest are
        # ignored; pinning an instance is both smaller and what we want.
        font = instantiateVariableFont(font, {"wght": WEIGHT}, inplace=False, updateFontNames=True)

    options = subset.Options()
    options.set(layout_features=["*"], name_IDs=["*"], notdef_outline=True, glyph_names=False)
    options.drop_tables += ["DSIG"]
    subsetter = subset.Subsetter(options=options)
    subsetter.populate(unicodes=[u for start, end in UNICODES for u in range(start, end + 1)])
    subsetter.subset(font)

    out.parent.mkdir(parents=True, exist_ok=True)
    font.save(str(out))
    font.close()

    import fontTools

    info = {
        "source": str(source),
        "source_sha256": _sha256(source),
        "output": str(out.relative_to(ROOT)).replace("\\", "/"),
        "output_bytes": out.stat().st_size,
        "output_sha256": _sha256(out),
        "weight": WEIGHT,
        "fonttools": fontTools.version,
    }
    return info


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("C:/Windows/Fonts/NotoSansSC-VF.ttf"))
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--check", action="store_true", help="只检查现有字体是否可用，不重建")
    args = parser.parse_args()

    if args.check:
        if not args.out.exists():
            print(f"missing: {args.out}")
            return 1
        from fontTools.ttLib import TTFont

        font = TTFont(str(args.out))
        family = font["name"].getDebugName(1)
        print(f"ok: {args.out.name} · {family} · {args.out.stat().st_size / 1024:.0f} KB")
        return 0

    info = build(args.source, args.out)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    MANIFEST.write_text(
        "# 内置字体\n\n"
        f"`{Path(str(info['output'])).name}` 由 `tools/build_fonts.py` 从 Noto Sans SC 生成：\n\n"
        f"- 源文件：`{info['source']}`（sha256 `{str(info['source_sha256'])[:16]}…`）\n"
        f"- 字重：{info['weight']}（可变字体已实例化）\n"
        f"- 覆盖：拉丁、标点、CJK 标点、U+4E00–U+9FFF、全角形式\n"
        f"- 体积：{int(info['output_bytes']) / 1024:.0f} KB\n"
        f"- fontTools {info['fonttools']}\n\n"
        "字体本身按 SIL Open Font License 1.1 分发（见 `OFL.txt`）。\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
