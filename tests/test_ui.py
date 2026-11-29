"""The local UI, driven over HTTP exactly as the browser drives it.

These tests start the real server on a free loopback port and speak to it with
`http.client`, so they cover the parts a unit test cannot: the multipart upload,
the session header, the block-before-run rule, and the same-origin preview.
"""

from __future__ import annotations

import http.client
import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from jdreport.ui.server import BANNER, UiServer, make_server
from jdreport.ui.state import STEPS

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PASSWORD = "fixture-pass-2026"
FILES = {
    "sales": ["sales_2026-09-24_2026-10-24.xlsx", "sales_2026-10-24_2026-11-23.xlsx"],
    "aftersales": ["aftersales_2026-09-24_2026-10-24.xlsx", "aftersales_2026-10-24_2026-11-13.xlsx"],
    "traffic": ["traffic_2026-10-24_2026-11-23.csv"],
}


class Client:
    """Tiny HTTP client: JSON for the API, bytes for the preview."""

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


@pytest.fixture()
def server(tmp_path: Path):
    httpd = make_server(port=0, upload_root=tmp_path / "uploads")
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd, httpd.server_address[1]
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


@pytest.fixture()
def client(server) -> Client:
    httpd, port = server
    httpd.quiet = True
    return Client(port)


def prepare(client: Client, *, through: str = "mapping") -> str:
    """Walk the fixture files in; returns the session id.

    ``through`` stops at ``files``, ``mapping`` (default), or ``run`` (a finished
    bundle, with the block finding confirmed).
    """
    client.open()
    for slot, names in FILES.items():
        for name in names:
            client.upload(slot, name)
    if through == "files":
        return client.session
    client.json("POST", "/api/password", body={"password": PASSWORD})
    client.json("GET", "/api/mapping")
    if through == "run":
        client.json("GET", "/api/checks")
        client.json(
            "POST",
            "/api/decide",
            body={"rule": "privacy.pii_column", "keep": False, "confirmed": True, "at": "2026-01-01T00:00:00"},
        )
        client.json("POST", "/api/run", body={})
        # A CI runner is slower than a laptop: a full run (clean + 15 charts +
        # two reports) can take a minute there.  Waiting 30 s made this test the
        # one flake that failed both Python legs together.
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            progress = client.json("GET", "/api/progress")
            if progress["status"] in {"done", "error"}:
                break
            time.sleep(0.5)
        assert progress["status"] == "done", progress
    return client.session


def test_index_prints_the_local_banner(client: Client) -> None:
    status, body, ctype = client.request("GET", "/")
    assert status == 200
    assert "text/html" in ctype
    text = body.decode("utf-8")
    assert BANNER in text
    assert all(step in text for step in STEPS)


def test_refuses_to_bind_anything_but_loopback() -> None:
    for host in ("0.0.0.0", "192.168.1.10", "example.com"):
        with pytest.raises(ValueError, match="loopback"):
            make_server(host=host, port=0)


def test_host_header_must_be_loopback(client: Client) -> None:
    status, body, _ = client.request("GET", "/", host="evil.example", session=False)
    assert status == 403
    assert "本机" in json.loads(body)["error"]


def test_files_are_inspected_and_periods_inferred(client: Client) -> None:
    prepare(client, through="files")
    data = client.json("GET", "/api/inspect")
    assert data["status"] == "files_selected"
    assert [file["filename"] for file in data["sales"]] == FILES["sales"]
    assert data["periods"] == ["P1=2026-09-24:2026-10-23", "P2=2026-10-24:2026-11-23"]
    assert data["overlap"] == [
        {
            "files": ["sales_2026-09-24_2026-10-24.xlsx", "sales_2026-10-24_2026-11-23.xlsx"],
            "from": "2026-10-24",
            "to": "2026-10-24",
        }
    ]


def test_wrong_password_is_reported_and_retried(client: Client) -> None:
    prepare(client, through="files")
    status, body, _ = client.request("POST", "/api/password", body={"password": "nope"})
    assert status == 400
    message = json.loads(body)["error"]
    # it must say what happened, not just "wrong": the person has to know whether
    # the file is broken, the password is wrong, or nothing was attempted at all
    assert "密码" in message and "打不开" in message

    opened = client.json("POST", "/api/password", body={"password": PASSWORD})
    assert opened["status"] == "mapped"
    encrypted = [file for file in opened["sales"] if file["encrypted"]]
    assert encrypted and all(file["unlocked"] for file in encrypted)
    # a fresh GET must show the same state, or the page "forgets" the unlock
    assert client.json("GET", "/api/inspect")["status"] == "mapped"


def test_locale_switches_the_report_language_and_reports_all(client: Client) -> None:
    prepare(client)
    assert client.json("GET", "/api/snapshot")["locales"] == ["zh-CN"]
    assert client.json("POST", "/api/locale", body={"locale": "all"})["locales"] == ["zh-CN", "en-US"]
    assert client.json("POST", "/api/locale", body={"locale": "en-US"})["locales"] == ["en-US"]
    status, body, _ = client.request("POST", "/api/locale", body={"locale": "klingon"})
    assert status == 400 and "语言" in json.loads(body)["error"]


def test_mapping_is_ready_and_names_the_pii_columns(client: Client) -> None:
    prepare(client)
    data = client.json("GET", "/api/mapping")
    assert data["ready"] is True
    assert data["missing_required"] == []
    assert set(data["pii_columns"]) == {"客户姓名", "客户地址", "联系电话", "虚拟号过期时间"}
    labels = {row["field"] for row in data["rows"]}
    assert {"order_id", "order_amount", "refund_amount", "visitors"} <= labels
    assert all(row["label"] != row["field"] for row in data["rows"])
    assert len(data["dimension_preview"]) == 20
    assert data["dimension_preview"][0]["variant"] in {"A1", "A2 Pro", "X9"}


def test_a_block_finding_must_be_confirmed_before_the_run(client: Client) -> None:
    prepare(client)
    checks = client.json("GET", "/api/checks")
    summary = checks["summary"]
    assert summary["block"] == 1
    assert len(checks["checks"]) == 9
    block = [check for check in checks["checks"] if check["level"] == "block"]
    assert block[0]["id"] == "privacy.pii_column"
    assert block[0]["title"] == "隐私列"

    status, body, _ = client.request("POST", "/api/run", body={})
    assert status == 400
    assert "确认" in json.loads(body)["error"]

    client.json("POST", "/api/decide", body={"rule": "privacy.pii_column", "confirmed": True})
    assert client.json("GET", "/api/checks")["summary"]["block"] == 1


def test_full_run_produces_a_bundle_and_a_preview(client: Client) -> None:
    prepare(client)
    client.json("GET", "/api/checks")
    client.json("POST", "/api/decide", body={"rule": "privacy.pii_column", "confirmed": True})

    client.json("POST", "/api/run", body={})
    for _ in range(120):
        progress = client.json("GET", "/api/progress")
        if progress["done"]:
            break
        threading.Event().wait(0.25)
    assert progress["done"], progress
    # If the run failed, say why: a bare assertion here once hid a PII gate
    # firing on a digit run inside a hash and took a while to find.
    assert progress["error"] is None, progress
    assert progress["log"], "the run should narrate its stages"

    result = client.json("GET", "/api/result")
    assert len(result["facts_hash"]) == 64
    assert result["charts"] == 15
    assert result["reports"]
    assert result["headline"]["P2 GMV"]["text"] == "212,021.86 元"

    status, page, ctype = client.request("GET", result["report_url"])
    assert status == 200
    assert "text/html" in ctype
    assert "经营分析" in page.decode("utf-8")

    status, _, _ = client.request("GET", result["zip_url"])
    assert status == 200


def test_snapshot_resumes_the_step_it_reached(client: Client) -> None:
    prepare(client)
    client.json("GET", "/api/checks")
    snapshot = client.json("GET", "/api/snapshot")
    assert snapshot["id"] == client.session
    assert snapshot["status"] == "checked"
    assert snapshot["step"] == "checks"
    assert len(snapshot["checks"]) == 9
    assert snapshot["repairable"]["trap.deleted_status_prefix"] == "GMV"
    assert snapshot["mapping"]["ready"] is True


def test_preview_needs_a_finished_run(client: Client) -> None:
    client.open()
    status, body, _ = client.request("GET", f"/preview/report.zh-CN.html?session={client.session}")
    assert status == 404
    assert "还没有结果" in json.loads(body)["error"]


def test_preview_cannot_escape_the_bundle(client: Client) -> None:
    prepare(client)
    client.json("GET", "/api/checks")
    client.json("POST", "/api/decide", body={"rule": "privacy.pii_column", "confirmed": True})
    client.json("POST", "/api/run", body={})
    for _ in range(120):
        if client.json("GET", "/api/progress")["done"]:
            break
        threading.Event().wait(0.25)
    status, _, _ = client.request("GET", f"/preview/../../manage.py?session={client.session}")
    assert status == 404


def test_the_ui_server_is_a_threading_httpserver(server) -> None:
    httpd, _ = server
    assert isinstance(httpd, UiServer)
    assert httpd.daemon_threads is True
    assert httpd.server_address[0] == "127.0.0.1"


def test_manual_mapping_overrides_one_field_of_one_file(client: Client) -> None:
    prepare(client)
    before = client.json("GET", "/api/mapping")
    row = next(r for r in before["rows"] if r["file"].endswith("2026-11-23.xlsx") and r["field"] == "invoice_type")
    assert row["column"] == "发票类型"

    after = client.json(
        "POST",
        "/api/remap",
        body={"file": row["file"], "field": "invoice_type", "column": "订单来源"},
    )
    changed = next(r for r in after["rows"] if r["file"] == row["file"] and r["field"] == "invoice_type")
    assert changed["column"] == "订单来源"
    assert changed["confidence"] == "manual"
    # the other file keeps its own resolution
    other = next(
        r for r in after["rows"] if r["file"].endswith("2026-10-24.xlsx") and r["field"] == "invoice_type"
    )
    assert other["column"] == "发票类型"

    restored = client.json(
        "POST", "/api/unmap", body={"file": row["file"], "field": "invoice_type"}
    )
    back = next(r for r in restored["rows"] if r["file"] == row["file"] and r["field"] == "invoice_type")
    assert back["column"] == "发票类型"
    assert back["confidence"] == "exact"


def test_remap_rejects_a_column_that_is_not_there(client: Client) -> None:
    prepare(client)
    status, body, _ = client.request(
        "POST",
        "/api/remap",
        body={"file": "sales_2026-10-24_2026-11-23.xlsx", "field": "order_id", "column": "不存在的列"},
    )
    assert status == 400
    assert "没有列" in json.loads(body)["error"]


def test_cancel_stops_the_run_and_leaves_no_bundle(client: Client) -> None:
    """Cancel is cooperative: it lands between phases and cleans up after itself."""
    prepare(client)
    client.json("GET", "/api/checks")
    client.json("POST", "/api/decide", body={"rule": "privacy.pii_column", "confirmed": True})
    client.json("POST", "/api/run", body={})
    try:
        client.json("POST", "/api/cancel", body={})
    except AssertionError:  # the run finished before the cancel arrived
        pytest.skip("the run completed before the cancel request landed")

    for _ in range(80):
        progress = client.json("GET", "/api/progress")
        if progress["done"]:
            break
        threading.Event().wait(0.25)
    assert progress["status"] == "error"
    assert progress["error"] == "已取消"
    assert "已取消" in "".join(progress["log"])
    assert progress["result"] is None
    assert not (Path(__file__).resolve().parents[1] / "out" / "ui" / client.session).exists()


def test_preview_pages_set_a_cookie_so_charts_load(client, server):
    """`<img src="charts/…">` inside the report carries no session header."""
    session_id = prepare(client, through="run")
    status, headers, _ = client.respond("GET", f"/preview/report.zh-CN.html?session={session_id}")
    assert status == 200
    cookie = headers.get("Set-Cookie") or headers.get("set-cookie") or ""
    assert cookie.startswith("jdreport_preview=")
    assert "Path=/preview" in cookie
    value = cookie.split(";")[0]
    chart = "/preview/charts/01_daily_gmv.png"
    status, _, image = client.respond("GET", chart, headers={"Cookie": value})
    assert status == 200 and image.startswith(b"\x89PNG")
    # Without the session or the cookie the same file is not served.
    status, _, _ = client.respond("GET", chart, session=False)
    assert status == 404


def test_the_page_can_say_it_is_working(client: Client) -> None:
    """A few seconds of silence looks like a hang; the page must say otherwise."""
    _, body, _ = client.request("GET", "/")
    text = body.decode("utf-8")
    assert 'id="busy"' in text
    assert "处理中" in text
    asset = client.request("GET", "/static/app.js")[1].decode("utf-8")
    assert "busyStart" in asset and "await slow(" in asset
