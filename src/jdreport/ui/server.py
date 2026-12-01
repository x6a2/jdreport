"""The local web UI: five screens, one process, loopback only.

Why the standard library instead of NiceGUI (HANDOFF §9.1 lists it as the first
choice): NiceGUI pulls in FastAPI, uvicorn, socket.io and a Vue front end, none
of which this UI needs, and every one of which would have to be bundled for the
portable zip.  ``http.server`` + Jinja2 (already a dependency for the report)
gives the same shape — one Python process, no network, no build step — with zero
new dependencies to freeze.  Recorded as D-34 in docs/DECISIONS.md.

Red lines honoured here:

* the socket binds ``127.0.0.1`` and refuses anything else, even if asked;
* ``Host`` must be a loopback name, which stops DNS rebinding from a web page;
* ``/preview/<path>`` resolves inside the run's bundle directory only;
* nothing is uploaded anywhere: the server never makes an outbound connection.
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import socket
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .i18n import DEFAULT_LANG, message, table
from .state import STEPS, Session, UiError

UI_DIR = Path(__file__).resolve().parent
UI_TEMPLATES = UI_DIR / "templates"
STATIC_DIR = UI_DIR / "static"

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
BANNER = "数据不会离开这台电脑 · data never leaves this machine"
PREVIEW_COOKIE = "jdreport_preview"

Route = Callable[["UiHandler", dict[str, Any]], Any]


@dataclass
class App:
    """Server-wide state: sessions, templates, where uploads land."""

    sessions: dict[str, Session] = field(default_factory=dict)
    upload_root: Path = Path("out") / "ui" / "uploads"
    lock: threading.Lock = field(default_factory=threading.Lock)
    started: float = field(default_factory=time.time)

    def session(self, session_id: str | None) -> Session:
        if not session_id:
            created = Session()
            with self.lock:
                self.sessions[created.id] = created
            return created
        try:
            return self.sessions[session_id]
        except KeyError as exc:
            raise UiError("会话已过期，请刷新页面") from exc

    def templates(self) -> Environment:
        return Environment(
            loader=FileSystemLoader(str(UI_TEMPLATES)),
            autoescape=select_autoescape(("html", "j2")),
            trim_blocks=True,
            lstrip_blocks=True,
        )


class UiHandler(BaseHTTPRequestHandler):
    server_version = "jdreport-ui/0.1"
    app: App  # set by serve()

    # -- plumbing ---------------------------------------------------------
    def log_message(self, fmt: str, *args: Any) -> None:
        if self.server.quiet:  # type: ignore[attr-defined]
            return
        sys.stderr.write(f"[ui] {self.address_string()} {fmt % args}\n")

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def _dispatch(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if not self._host_ok():
            self._send_json({"error": "只接受本机访问"}, HTTPStatus.FORBIDDEN)
            return
        try:
            if method == "GET" and path in ("/", "/index.html"):
                self._send_html(self._render_index(parsed.query))
                return
            if method == "GET" and path.startswith("/static/"):
                self._send_static(path[len("/static/") :])
                return
            if method == "GET" and path.startswith("/preview/"):
                self._send_preview(path[len("/preview/") :])
                return
            handler = ROUTES.get((method, path))
            if handler is None:
                self._send_json({"error": f"no route for {method} {path}"}, HTTPStatus.NOT_FOUND)
                return
            payload = self._read_json() if method == "POST" else {}
            result = handler(self, payload)
            self._send_json(result if result is not None else {"ok": True})
        except UiError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            sys.stderr.write(f"[ui] {method} {path} failed: {exc!r}\n")
            self._send_json({"error": f"{type(exc).__name__}: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0].strip().lower()
        return host in LOOPBACK or host == ""

    def _session(self) -> Session:
        return self.app.session(self.headers.get("X-Session"))

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype == "application/json":
            try:
                return json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError as exc:
                raise UiError(f"请求不是合法 JSON: {exc}") from exc
        if ctype.startswith("multipart/form-data"):
            return self._read_multipart(raw, self.headers.get("Content-Type") or "")
        raise UiError(f"unsupported content type {ctype!r}")

    def _read_multipart(self, raw: bytes, content_type: str) -> dict[str, Any]:
        from email.parser import BytesParser
        from email.policy import default

        message = BytesParser(policy=default).parsebytes(
            b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n" + raw
        )
        if not message.is_multipart():
            raise UiError("multipart body expected")
        slot = "sales"
        saved: list[str] = []
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            filename = part.get_filename()
            if name == "slot":
                slot = (part.get_payload(decode=True) or b"").decode("utf-8").strip() or "sales"
            elif filename:
                target = self.app.upload_root / self._session().id
                target.mkdir(parents=True, exist_ok=True)
                safe = re.sub(r"[^\w.\-]+", "_", Path(filename).name)
                destination = target / safe
                destination.write_bytes(part.get_payload(decode=True) or b"")
                saved.append(str(destination))
        if not saved:
            raise UiError("没有收到文件")
        return {"slot": slot, "paths": saved}

    # -- responses --------------------------------------------------------
    def _send_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_static(self, name: str) -> None:
        path = (STATIC_DIR / name).resolve()
        if not str(path).startswith(str(STATIC_DIR.resolve())) or not path.is_file():
            self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        body = path.read_bytes()
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{mime}; charset=utf-8" if mime.startswith("text/") else mime)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_preview(self, rest: str) -> None:
        # An <iframe> cannot carry the X-Session header, so the id rides in the URL.
        # The report's own <img src="charts/..."> requests carry neither the header nor
        # the query string, so the first (HTML) response also plants a scoped cookie that
        # the browser replays for the images.
        query = urlparse(self.path).query
        session_id = (
            parse_qs(query).get("session", [None])[0]
            or self.headers.get("X-Session")
            or _cookie(self.headers.get("Cookie"), PREVIEW_COOKIE)
        )
        session = self.app.session(session_id)
        if not session.result:
            self._send_json({"error": "还没有结果"}, HTTPStatus.NOT_FOUND)
            return
        root = session.out.resolve()
        # the zip sits next to the bundle directory, not inside it
        if rest == f"{root.name}.zip":
            target = (root.parent / rest).resolve()
        else:
            target = (root / rest).resolve()
        allowed = target == root.parent / f"{root.name}.zip" or str(target).startswith(str(root) + os.sep)
        if not allowed or not target.is_file():
            self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        body = target.read_bytes()
        mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        if mime.startswith("text/html"):
            self.send_header(
                "Set-Cookie",
                f"{PREVIEW_COOKIE}={session.id}; Path=/preview; SameSite=Strict; HttpOnly",
            )
        self.end_headers()
        self.wfile.write(body)

    def _render_index(self, query: str = "") -> str:
        """The page in the session's language.

        Rendered server-side rather than translated by the script, so the first
        paint is already the right language — a flash of Chinese in an English
        window looks like a bug, and the reader has no idea it will fix itself.
        """
        session = self._session_or_none(query, include_draft=True)
        lang = session.lang if session else DEFAULT_LANG
        bilingual = session.bilingual if session else False
        template = self.app.templates().get_template("ui.html.j2")
        return template.render(
            steps=STEPS,
            version=_version(),
            lang=lang,
            bilingual=bilingual,
            strings=table(lang),
            t=lambda key, **values: message(lang, key, **values),
        )

    def _session_or_none(self, query: str = "", *, include_draft: bool = False) -> Session | None:
        """The session a page belongs to: query string, then cookie, then the draft."""
        raw = parse_qs(query or "").get("session", [None])[0] or _cookie(
            self.headers.get("Cookie"), PREVIEW_COOKIE
        )
        if not raw and include_draft:
            draft = self.headers.get("X-Session")
            if draft:
                raw = draft
        if not raw:
            return None
        try:
            return self.app.session(raw)
        except UiError:
            return None


def _cookie(header: str | None, name: str) -> str | None:
    """One cookie out of a Cookie header, without pulling in a framework."""
    for part in (header or "").split(";"):
        key, _, value = part.strip().partition("=")
        if key == name and value:
            return value
    return None


def _version() -> str:
    from .. import __version__

    return __version__


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------
def new_session(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    session = handler.app.session(None)
    return {"id": session.id, "status": session.status}


def add_files(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    session = handler._session()
    slot = str(payload.get("slot") or "sales")
    paths = payload.get("paths") or []
    if isinstance(paths, str):
        paths = [paths]
    return session.add_files(slot, [Path(p) for p in paths])


def remove_file(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    session = handler._session()
    return session.remove_file(str(payload.get("slot") or "sales"), str(payload.get("name") or ""))


def inspect(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    session = handler._session()
    # Flat on purpose: the page reads ``data.sales``, ``data.inferred_periods``
    # and ``data.overlap``, the same shape ``Session.snapshot`` hands back.
    data = session.inspect()
    data["status"] = session.status
    data["periods"] = list(session.periods)
    return data


def unlock(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    session = handler._session()
    data = session.unlock(str(payload.get("password") or ""))
    data["status"] = session.status
    return data


def periods(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    session = handler._session()
    values = payload.get("periods") or []
    session.periods = [str(v) for v in values]
    return {"periods": session.periods}


def mapping(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    session = handler._session()
    if payload.get("header_rows") is not None:
        session.header_rows.update({str(k): int(v) for k, v in payload["header_rows"].items()})
    return session.mapping()


def save_profile(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    session = handler._session()
    path = session.save_profile()
    return {"path": str(path)}


def checks(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    return handler._session().run_checks()


def decide(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    session = handler._session()
    return session.decide(
        str(payload.get("rule") or ""),
        keep=bool(payload.get("keep")),
        confirmed=bool(payload.get("confirmed")),
        at=str(payload.get("at") or time.strftime("%Y-%m-%dT%H:%M:%S%z")),
    )


def run(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    return handler._session().start()


def snapshot(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    return handler._session().snapshot()


def progress(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    session = handler._session()
    data = session.progress()
    data["status"] = session.status
    return data


def remap(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    return handler._session().remap(
        str(payload.get("file") or ""), str(payload.get("field") or ""), str(payload.get("column") or "")
    )


def unmap(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    return handler._session().clear_remap(str(payload.get("file") or ""), str(payload.get("field") or ""))


def header_row(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    return handler._session().set_header_row(
        str(payload.get("file") or ""), int(payload.get("row") or 0)
    )


def lang(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    return handler._session().set_lang(str(payload.get("lang") or ""))


def bilingual(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    return handler._session().set_bilingual(bool(payload.get("bilingual")))


def locale(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    """Older pages sent a report language; keep them working."""
    return handler._session().set_locale(str(payload.get("locale") or ""))


def cancel(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    return handler._session().cancel()


def result(handler: UiHandler, payload: dict[str, Any]) -> dict[str, Any]:
    session = handler._session()
    if not session.result:
        raise UiError("还没有结果")
    files = sorted(
        ({"name": p.name, "bytes": p.stat().st_size} for p in session.out.rglob("*") if p.is_file()),
        key=lambda item: item["name"],
    )
    reports = [
        {"locale": name, "url": f"/preview/report.{name}.html?session={session.id}"}
        for name in session.locales
        if (session.out / f"report.{name}.html").exists()
    ]
    return {
        **session.result,
        "files": files,
        "reports": reports,
        "report_url": reports[0]["url"] if reports else f"/preview/report.{session.locale}.html?session={session.id}",
        "zip_url": f"/preview/{session.out.name}.zip?session={session.id}",
        "facts_url": f"/preview/facts.json?session={session.id}",
        "session": session.id,
    }


ROUTES: dict[tuple[str, str], Route] = {
    ("POST", "/api/session"): new_session,
    ("POST", "/api/files"): add_files,
    ("POST", "/api/remove"): remove_file,
    ("GET", "/api/inspect"): inspect,
    ("POST", "/api/password"): unlock,
    ("POST", "/api/periods"): periods,
    ("POST", "/api/lang"): lang,
    ("POST", "/api/bilingual"): bilingual,
    ("POST", "/api/locale"): locale,
    ("POST", "/api/header-row"): header_row,
    ("GET", "/api/mapping"): mapping,
    ("GET", "/api/checks"): checks,
    ("POST", "/api/decide"): decide,
    ("POST", "/api/remap"): remap,
    ("POST", "/api/unmap"): unmap,
    ("POST", "/api/save-profile"): save_profile,
    ("POST", "/api/run"): run,
    ("POST", "/api/cancel"): cancel,
    ("GET", "/api/snapshot"): snapshot,
    ("GET", "/api/progress"): progress,
    ("GET", "/api/result"): result,
}


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------
class UiServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, str | int], app: App, *, quiet: bool = False):
        super().__init__(address, UiHandler)
        self.app = app
        self.quiet = quiet


def make_server(host: str = "127.0.0.1", port: int = 8765, *, upload_root: Path | None = None) -> UiServer:
    if host not in LOOPBACK:
        raise ValueError(f"the UI only binds loopback, refusing {host!r}")
    app = App()
    if upload_root is not None:
        app.upload_root = upload_root
    server = UiServer((host, int(port)), app, quiet=True)
    UiHandler.app = app
    return server


def serve(port: int = 8765, *, host: str = "127.0.0.1", open_browser: bool = True, quiet: bool = False) -> None:
    server = make_server(host, port)
    actual = server.server_address[1]
    url = f"http://127.0.0.1:{actual}/"
    print(BANNER)
    print(f"jdreport {_version()} · {url}")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def free_port() -> int:
    """A loopback port the OS says is free (used by the CLI and the tests)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
