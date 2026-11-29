"""Opening password-protected exports.

The password is a secret with a very short life: it exists as a local variable
inside one call, is handed to ``msoffcrypto``, and is never written to disk, to
``manifest.json``, to ``run.log`` or to an exception message.  Everything this
module raises says *which file* needs a password, never what was tried.

Two input channels, in order:

1. an interactive terminal prompt (``getpass``: no echo, no shell history);
2. the environment variable ``JDREPORT_PASSWORD``, for CI and scripted runs.

With neither available we raise :class:`PasswordRequired` instead of hanging on
a terminal that does not exist.
"""

from __future__ import annotations

import getpass
import io
import os
import sys
from pathlib import Path

ENV_VAR = "JDREPORT_PASSWORD"


class PasswordRequired(Exception):
    """An encrypted file needs a password and none is available."""

    def __init__(self, path: str | Path, reason: str = "") -> None:
        self.path = str(path)
        self.reason = reason
        message = f"{self.path} is password-protected"
        if reason:
            message += f" ({reason})"
        message += f". Set {ENV_VAR} or run with a terminal to be prompted."
        super().__init__(message)


class DecryptionError(Exception):
    """The file is encrypted and the supplied password did not open it."""


def is_encrypted(path: str | Path) -> bool:
    """True when the OLE container really holds an Office encrypted package."""
    from .sniff import OLE_MAGIC, _has_encrypted_package

    with open(path, "rb") as handle:
        head = handle.read(8)
        if head != OLE_MAGIC:
            return False
        handle.seek(0)
        return _has_encrypted_package(handle.read())


def decrypt_bytes(data: bytes, password: str) -> bytes:
    """Return the decrypted workbook bytes. Never echoes the password."""
    if not password:
        raise PasswordRequired("<bytes>", "empty password")
    import msoffcrypto

    try:
        office = msoffcrypto.OfficeFile(io.BytesIO(data))
        office.load_key(password=password)
        out = io.BytesIO()
        office.decrypt(out)
    except Exception as exc:  # msoffcrypto raises several unrelated types
        raise DecryptionError(
            "could not decrypt: the password is wrong or the file uses an "
            "unsupported encryption scheme"
        ) from exc
    return out.getvalue()


def obtain_password(
    path: str | Path,
    *,
    env_var: str = ENV_VAR,
    allow_prompt: bool | None = None,
) -> str:
    """Get a password for ``path`` from the environment or an interactive prompt."""
    from_env = os.environ.get(env_var, "")
    if from_env:
        return from_env

    if allow_prompt is None:
        allow_prompt = sys.stdin is not None and sys.stdin.isatty()
    if not allow_prompt:
        raise PasswordRequired(path, f"{env_var} is not set and stdin is not a terminal")

    prompt = f"Password for {Path(path).name}: "
    password = getpass.getpass(prompt)
    if not password:
        raise PasswordRequired(path, "empty password entered")
    return password


def decrypt_file(path: str | Path, password: str | None = None) -> bytes:
    """Read ``path`` and return plain workbook bytes, prompting if necessary."""
    from .sniff import sniff_path

    with open(path, "rb") as handle:
        data = handle.read()
    sniffed = sniff_path(path, ["utf-8-sig", "utf-8", "gbk", "gb18030"])
    if not sniffed.encrypted:
        return data
    return decrypt_bytes(data, password or obtain_password(path))
