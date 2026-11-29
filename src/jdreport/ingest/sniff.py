"""Detect what a file actually is, before reading a single cell.

Three questions, in this order:

1. Is it an OLE container (``d0cf11e0``)?  If yes it is either an encrypted
   Office file (``EncryptedPackage`` stream) or a legacy ``.xls`` workbook.
   The two look identical from the outside, so we must open the container.
2. If it is plain bytes: ``PK\\x03\\x04`` means xlsx.
3. Otherwise treat it as delimited text and work out the encoding.

The extension is never consulted: exports are routinely mislabelled, and a
``.xlsx`` that is really a CSV would otherwise fail with an opaque zip error.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Format = Literal["xlsx", "xls", "csv"]

ZIP_MAGIC = b"PK\x03\x04"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


class SniffError(Exception):
    """The file cannot be classified as a supported table."""


@dataclass(frozen=True)
class SniffResult:
    fmt: Format
    encoding: str | None
    encrypted: bool
    detail: str


def _has_encrypted_package(data: bytes) -> bool:
    """True when the OLE container holds an Office ``EncryptedPackage`` stream."""
    try:
        import olefile
    except ImportError:  # pragma: no cover - olefile ships with msoffcrypto
        return False
    with olefile.OleFileIO(io.BytesIO(data)) as ole:
        return ole.exists("EncryptedPackage")


def _decode_head(data: bytes, encoding: str) -> str | None:
    # Decode a prefix, not the whole file: a 40 MB CSV must not be read twice.
    head = data[:65536]
    # Never cut a multi-byte character in half at the boundary.
    try:
        return head.decode(encoding)
    except UnicodeDecodeError as exc:
        if exc.start >= len(head) - 4:
            try:
                return head[: exc.start].decode(encoding)
            except UnicodeDecodeError:
                return None
        return None


def sniff_bytes(data: bytes, encodings: list[str]) -> SniffResult:
    if data.startswith(ZIP_MAGIC):
        return SniffResult("xlsx", None, False, "zip magic")

    if data.startswith(OLE_MAGIC):
        if _has_encrypted_package(data):
            return SniffResult("xlsx", None, True, "OLE container with EncryptedPackage")
        return SniffResult("xls", None, False, "OLE container without EncryptedPackage")

    for encoding in encodings:
        if _decode_head(data, encoding) is not None:
            return SniffResult("csv", encoding, False, f"text decoded as {encoding}")
    raise SniffError(
        "file is neither an Office container nor text in any of: " + ", ".join(encodings)
    )


def sniff_path(path: str | Path, encodings: list[str]) -> SniffResult:
    with open(path, "rb") as handle:
        data = handle.read()
    return sniff_bytes(data, encodings)
