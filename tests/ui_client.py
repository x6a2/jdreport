"""A tiny HTTP client for the local UI, shared by the UI tests.

The tests speak to a real server on a free loopback port with `http.client`, so
they cover the parts a unit test cannot: the multipart upload, the session
header, the block-before-run rule, and the same-origin preview.
"""

from __future__ import annotations

import http.client
import json
import uuid
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PASSWORD = "fixture-pass-2026"
FILES = {
    "sales": ["sales_2026-09-24_2026-10-24.xlsx", "sales_2026-10-24_2026-11-23.xlsx"],
    "aftersales": ["aftersales_2026-09-24_2026-10-24.xlsx", "aftersales_2026-10-24_2026-11-13.xlsx"],
    "traffic": ["traffic_2026-10-24_2026-11-23.csv"],
}

__all__ = ["FILES", "FIXTURES", "PASSWORD", "Client"]


class Client:
    """JSON for the API, bytes for the preview."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.session: str | None = None

    def _conn(self) -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)

    def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        raw: bytes | None = None,
        content_type: str | None = None,
        host: str | None = None,
        session: bool = True,
    ) -> tuple[int, bytes, str]:
        conn = self._conn()
        headers: dict[str, str] = {}
        if session and self.session:
            headers["X-Session"] = self.session
        if host:
            headers["Host"] = host
        payload = raw
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if content_type:
            headers["Content-Type"] = content_type
        if payload is not None:
            headers["Content-Length"] = str(len(payload))
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        data = response.read()
        ctype = response.getheader("Content-Type") or ""
        conn.close()
        return response.status, data, ctype

    def respond(self, method: str, path: str, **kwargs: Any):
        """(status, headers, body) — the preview test needs the Set-Cookie."""
        conn = self._conn()
        headers: dict[str, str] = {}
        if self.session and kwargs.pop("session", True):
            headers["X-Session"] = self.session
        extra = kwargs.pop("headers", None) or {}
        headers.update(extra)
        conn.request(method, path, headers=headers)
        response = conn.getresponse()
        data = response.read()
        result = (response.status, dict(response.getheaders()), data)
        conn.close()
        return result

    def json(self, method: str, path: str, **kwargs: Any) -> Any:
        status, data, _ = self.request(method, path, **kwargs)
        assert status < 400, f"{method} {path} -> {status}: {data[:400]!r}"
        return json.loads(data.decode("utf-8")) if data else None

    def open(self) -> None:
        self.session = self.json("POST", "/api/session", body={})["id"]

    def upload(self, slot: str, name: str) -> None:
        boundary = uuid.uuid4().hex
        path = FIXTURES / name
        body = b"".join(
            [
                f"--{boundary}\r\n".encode(),
                b'Content-Disposition: form-data; name="slot"\r\n\r\n',
                slot.encode(),
                b"\r\n",
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="file"; filename="{name}"\r\n'.encode(),
                b"Content-Type: application/octet-stream\r\n\r\n",
                path.read_bytes(),
                b"\r\n",
                f"--{boundary}--\r\n".encode(),
            ]
        )
        status, data, _ = self.request(
            "POST",
            "/api/files",
            raw=body,
            content_type=f"multipart/form-data; boundary={boundary}",
        )
        assert status == 200, data
