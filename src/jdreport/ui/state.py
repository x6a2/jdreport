"""The five-screen workflow, as state rather than as HTML.

The server in :mod:`jdreport.ui.server` never touches pandas; it translates
HTTP into calls on :class:`Session` and renders whatever the session says.  That
split is what makes the UI testable without a browser: every screen is a method
that returns plain data, and the tests call them directly.

State machine (HANDOFF §8)::

    idle -> files_selected -> mapped -> checked -> running -> done

Every step can be redone; redoing a step never clears an earlier one unless the
earlier data stopped being true (adding a file invalidates the mapping preview,
because the header may now be different).
"""

from __future__ import annotations

import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..checks.engine import summarize
from ..ingest.crypto import DecryptionError, PasswordRequired
from ..ingest.naming import filename_window
from ..ingest.reader import RawTable, TableFormatError, read_table
from ..ingest.sniff import sniff_path
from ..mapping.profile import Profile
from ..metrics.structure import _brand_of, _variant_of
from ..periods import parse_periods
from ..pipeline import (
    AnalysisRequest,
    Cancelled,
    PipelineError,
    analyze,
    periods_from_filenames,
)
from .i18n import LANGS

STEPS = ("files", "mapping", "checks", "run", "result")

#: Repairs that actually change rows.  Everything else is a note: switching it
#: off changes what is written down, not what is counted (D-24).
REPAIRABLE = {
    "trap.dup_day_across_files": "件数",
    "trap.deleted_status_prefix": "GMV",
    "privacy.pii_column": "隐私",
}

MAX_PASSWORD_ATTEMPTS = 3

#: JD's own export names look like
#: ``订单明细信息--2026-09-24-00-00-00-TO-2026-10-24-23-59-59--109999999999.xlsx``
#: Our fixtures use ``sales_2026-09-24_2026-10-24.xlsx``.  Both have to be read.
_FILENAME_WINDOW = re.compile(
    r"(\d{4}-\d{2}-\d{2})(?:-\d{2}-\d{2}-\d{2})?\s*-?\s*(?:TO|to|至)\s*-?\s*(\d{4}-\d{2}-\d{2})"
    r"|(\d{4}-\d{2}-\d{2})[_~](\d{4}-\d{2}-\d{2})"
)


class UiError(RuntimeError):
    """A problem the user can fix on screen, with a message written for them."""


@dataclass
class Session:
    """One browser tab's worth of work."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created: float = field(default_factory=time.time)
    status: str = "idle"
    files: dict[str, list[Path]] = field(default_factory=lambda: {"sales": [], "aftersales": [], "traffic": []})
    sheets: dict[str, int] = field(default_factory=lambda: {"sales": 0, "aftersales": 0, "traffic": 0})
    password: str | None = None
    password_attempts: int = 0
    unlocked: set[str] = field(default_factory=set)  # filenames this password opened
    overrides: dict[str, str] = field(default_factory=dict)
    confirmations: dict[str, str] = field(default_factory=dict)
    header_rows: dict[str, int] = field(default_factory=dict)  # filename -> 1-based row
    profile_patch: dict[str, Any] = field(default_factory=dict)
    periods: list[str] = field(default_factory=list)
    out: Path = Path("out/ui")
    lang: str = "zh-CN"  # the language of the interface itself
    bilingual: bool = False  # also write the other language's report
    locale: str = "zh-CN"
    locales: tuple[str, ...] = ("zh-CN",)
    checks: list[dict[str, Any]] = field(default_factory=list)
    preview: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] | None = None
    log: list[str] = field(default_factory=list)
    error: str | None = None
    column_overrides: dict[str, dict[str, str]] = field(default_factory=dict)
    cancelled: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # -- files ------------------------------------------------------------
    def add_files(self, slot: str, paths: list[Path]) -> dict[str, Any]:
        if slot not in self.files:
            raise UiError(f"unknown slot {slot!r}")
        for path in paths:
            if not path.exists():
                raise UiError(f"file not found: {path}")
            if path not in self.files[slot]:
                self.files[slot].append(path)
        self.status = "files_selected" if self.files["sales"] else "idle"
        self._invalidate(from_step="mapping")
        return self.inspect()

    def remove_file(self, slot: str, name: str) -> dict[str, Any]:
        self.files[slot] = [p for p in self.files[slot] if p.name != name]
        self.header_rows.pop(name, None)
        self.status = "files_selected" if self.files["sales"] else "idle"
        self._invalidate(from_step="mapping")
        return self.inspect()

    def _invalidate(self, *, from_step: str) -> None:
        self.checks = []
        self.result = None
        if from_step == "mapping":
            self.preview = {}

    def inspect(self) -> dict[str, Any]:
        """Screen 1: what is in each slot, and what the file really is."""
        slots = {}
        warnings: list[str] = []
        for slot, paths in self.files.items():
            rows = []
            for path in paths:
                info: dict[str, Any] = {"filename": path.name, "bytes": path.stat().st_size}
                try:
                    sniffed = sniff_path(path, encodings=_encodings(None))
                    info.update(
                        format=sniffed.fmt,
                        encoding=sniffed.encoding,
                        encrypted=sniffed.encrypted,
                        unlocked=(not sniffed.encrypted) or path.name in self.unlocked,
                        detail=sniffed.detail,
                    )
                except Exception as exc:
                    info.update(error=str(exc))
                info["header_row"] = self.header_rows.get(path.name)
                rows.append(info)
            slots[slot] = rows
        if self.files["sales"]:
            self.periods = _infer_periods(self.files["sales"])
            slots["inferred_periods"] = list(self.periods)
            if not self.periods:
                warnings.append("无法从文件名推断日期区间，请手动填写期间")
        slots["warnings"] = warnings
        slots["overlap"] = self._overlap_preview()
        return slots

    def _overlap_preview(self) -> list[dict[str, Any]]:
        """Overlap days, guessed from the filenames before anything is read.

        A real answer needs the dated rows, which is the check stage's job; this
        is here so screen 1 can already say "these two files share 2026-10-24"
        instead of waiting for the analysis to complain about it.
        """
        windows = []
        for path in self.files["sales"]:
            window = filename_window(path.name)
            if window:
                windows.append((path.name, window[0], window[1]))
        out = []
        for index, (name_a, start_a, end_a) in enumerate(windows):
            for name_b, start_b, end_b in windows[index + 1 :]:
                overlap = (max(start_a, start_b), min(end_a, end_b))
                if overlap[0] <= overlap[1]:
                    out.append({"files": [name_a, name_b], "from": overlap[0], "to": overlap[1]})
        return out

    # -- snapshot ---------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        """Everything needed to repaint the page after a refresh.

        A reload should not throw away a session: the browser keeps the id and
        asks for this.  Each piece is optional, so a half-finished session
        resumes on the step it actually reached.
        """
        step = {
            "idle": "files",
            "files_selected": "files",
            "mapped": "mapping",
            "checked": "checks",
            "running": "run",
            "done": "result",
            "error": "run",
        }.get(self.status, "files")
        data: dict[str, Any] = {
            "id": self.id,
            "status": self.status,
            "step": step,
            "periods": list(self.periods),
            "lang": self.lang,
            "bilingual": self.bilingual,
            "locale": self.locale,
            "locales": list(self.locales),
            "inspect": self.inspect(),
            "mapping": None,
            "checks": list(self.checks),
            "repairable": dict(REPAIRABLE),
            "progress": self.progress(),
            "result": self.result,
        }
        if self.files["sales"]:
            keep = self.status
            try:
                data["mapping"] = self.mapping()
            except Exception:
                data["mapping"] = None
            if keep in ("checked", "running", "done", "error"):
                self.status = keep
        return data

    # -- password ---------------------------------------------------------
    def unlock(self, password: str) -> dict[str, Any]:
        """Try the password by actually reading the file, then keep it in memory.

        The candidate has to be in place before the read, otherwise the check
        validates the *previous* password and every attempt fails.
        """
        self.password_attempts += 1
        if self.password_attempts > MAX_PASSWORD_ATTEMPTS:
            raise UiError("密码错误次数过多，请重新选择文件")
        previous = self.password
        self.password = password
        try:
            opened, failures = _open_files(self)
        except (PasswordRequired, DecryptionError) as exc:
            # both mean the same thing to the person typing: that password did not open it
            self.password = previous
            self.unlocked = set()
            raise UiError(f"这个密码打不开：{_reason(exc)}") from exc
        except (TableFormatError, PipelineError) as exc:
            self.password = previous
            raise UiError(f"读不了这个文件：{exc}") from exc
        if not opened:
            self.password = previous
            raise UiError("这个密码打不开：" + (failures[0] if failures else "没有可读的文件"))
        self.password_attempts = 0
        self.unlocked = opened
        if self.status == "files_selected":
            # the files are readable now, so the mapping screen has something to show
            self.status = "mapped"
        return self.inspect()

    def set_header_row(self, filename: str, row: int) -> dict[str, Any]:
        """The user says which row is the header; 0 means "find it yourself"."""
        known = {path.name for paths in self.files.values() for path in paths}
        if filename not in known:
            raise UiError(f"没有这个文件：{filename}")
        if row <= 0:
            self.header_rows.pop(filename, None)
        elif row > 500:
            raise UiError("表头行号太大了")
        else:
            self.header_rows[filename] = row
        self._invalidate(from_step="mapping")
        return self.mapping()

    def set_lang(self, value: str) -> dict[str, Any]:
        """The language of the interface, and of the report it writes.

        One control, because a reader who chose English is stating a preference
        about the whole session, not only about one artefact.  ``bilingual``
        keeps the other report as a second file.
        """
        value = (value or "").strip()
        if value not in LANGS:
            raise UiError(f"不认识的语言 / unknown language: {value}")
        self.lang = value
        self.locale = value
        others = [code for code in LANGS if code != value]
        self.locales = (value, *others) if self.bilingual else (value,)
        return self.snapshot()

    def set_bilingual(self, on: bool) -> dict[str, Any]:
        """Write both reports, keeping the chosen language first."""
        self.bilingual = bool(on)
        others = [code for code in LANGS if code != self.lang]
        self.locales = (self.lang, *others) if self.bilingual else (self.lang,)
        self.locale = self.lang
        return self.snapshot()

    def set_locale(self, value: str) -> dict[str, Any]:
        """Kept for callers from older pages: "all" means bilingual."""
        if value == "all":
            return self.set_bilingual(True)
        self.bilingual = False
        return self.set_lang(value)

    # -- mapping ----------------------------------------------------------
    def mapping(self) -> dict[str, Any]:
        """Screen 2: fields, confidence, PII columns, dimension preview."""
        profile = Profile.load().with_patch(self.profile_patch)
        rows: list[dict[str, Any]] = []
        tables = self._tables()
        for slot in ("sales", "aftersales", "traffic"):
            for table in tables.get(slot, []):
                resolution = profile.resolve_table(slot, table)
                patch = self.column_overrides.get(table.filename) or {}
                if patch:
                    resolution = resolution.with_overrides(table.columns, patch)
                for name, spec in profile.fields(slot).items():
                    column = resolution.mapping.get(name)
                    if name in patch and name in resolution.mapping:
                        confidence = "manual"
                    elif name in resolution.via_alias:
                        confidence = "exact"
                    else:
                        confidence = "loose" if column is not None else "none"
                    rows.append(
                        {
                            "slot": slot,
                            "file": table.filename,
                            "field": name,
                            "label": _label(slot, name),
                            "required": spec.required,
                            "column": table.columns[column] if column is not None else None,
                            "confidence": confidence,
                            "header_row": table.header_row,
                            "columns": list(table.columns),
                        }
                    )
        pii = sorted({c for cols in ((profile.section("privacy", default={}) or {}).get("drop_columns") or {}).values() for c in cols})
        present_pii = sorted(
            {c for t in tables.get("sales", []) for c in t.columns if c in pii}
        )
        preview = self._dimension_preview(profile, tables.get("sales", []))
        missing = sorted({r["field"] for r in rows if r["required"] and r["column"] is None})
        return {
            "rows": rows,
            "pii_columns": present_pii,
            "pii_dropped_by_default": bool(present_pii),
            "missing_required": missing,
            "ready": not missing,
            "dimension_preview": preview,
            "header_rows": {name: r["header_row"] for name, r in
                            ((t.filename, {"header_row": t.header_row}) for t in tables.get("sales", []))},
        }

    def _dimension_preview(self, profile: Profile, tables: list[RawTable]) -> list[dict[str, Any]]:
        if not tables:
            return []
        out = []
        for table in tables:
            resolution = profile.resolve_table("sales", table)
            column = resolution.mapping.get("sku_name")
            if column is None:
                continue
            for row in table.rows[:20]:
                value = row[column] if column < len(row) else None
                out.append({"name": value, "variant": _variant(profile, value), "brand": _brand(profile, value)})
            if out:
                break
        return out[:20]

    def _tables(self) -> dict[str, list[RawTable]]:
        tables: dict[str, list[RawTable]] = {}
        profile = Profile.load()
        for slot, paths in self.files.items():
            items = []
            for path in paths:
                items.append(
                    read_table(
                        path,
                        slot=slot,
                        aliases=profile.aliases(slot),
                        encodings=_encodings(profile),
                        password=self.password,
                        header_row=self.header_rows.get(path.name),
                    )
                )
            tables[slot] = items
        if tables.get("sales"):
            self.status = "mapped"
        return tables

    def remap(self, filename: str, field: str, column: str) -> dict[str, Any]:
        """Point one field at one column of one file (screen 2, manual fix)."""
        tables = self._tables()
        table = next((t for items in tables.values() for t in items if t.filename == filename), None)
        if table is None:
            raise UiError(f"没有这个文件：{filename}")
        if column not in table.columns:
            raise UiError(f"这个文件没有列「{column}」")
        self.column_overrides.setdefault(filename, {})[field] = column
        return self.mapping()

    def clear_remap(self, filename: str, field: str) -> dict[str, Any]:
        fields = self.column_overrides.get(filename) or {}
        fields.pop(field, None)
        if not fields:
            self.column_overrides.pop(filename, None)
        return self.mapping()

    def save_profile(self) -> Path:
        """Write the mapping to ``profiles/p_<hash8>.yaml`` (name has no store)."""
        import hashlib

        import yaml

        payload = {
            "profile_id": "jd_ui@1",
            "schema_version": "1.0",
            "platform": "jd",
            "display_name": "UI 映射",
            "based_on": "jd_default@1",
            "overrides": {"header_rows": dict(self.header_rows)},
        }
        digest = hashlib.sha256(repr(sorted(self.header_rows.items())).encode()).hexdigest()[:8]
        path = Path("profiles") / f"p_{digest}.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
        return path

    # -- checks -----------------------------------------------------------
    def run_checks(self) -> dict[str, Any]:
        """Screen 3: the findings, with the money at stake."""
        result = analyze(self._request(dry_run=True, report=False))
        self.checks = []
        for check in result.checks:
            record = check.as_dict()
            record["title"] = _CHECK_TITLES.get(record["id"], record["id"])
            self.checks.append(record)
        self.preview = {
            "summary": summarize(result.checks),
            "coverage": result.coverage,
            "periods": result.facts["periods"],
        }
        self.status = "checked"
        return {"checks": self.checks, **self.preview, "repairable": REPAIRABLE}

    def decide(self, rule_id: str, *, keep: bool, confirmed: bool, at: str) -> dict[str, Any]:
        if rule_id not in {c["id"] for c in self.checks}:
            raise UiError(f"unknown finding {rule_id!r}")
        if keep:
            self.overrides[rule_id] = "keep"
        else:
            self.overrides.pop(rule_id, None)
        if confirmed:
            self.confirmations[rule_id] = at
        return self.run_checks()

    # -- run --------------------------------------------------------------
    def start(self) -> dict[str, Any]:
        if self.status == "running":
            return self.progress()
        self.checks = [c for c in self.checks] or self.run_checks()["checks"]
        unresolved = [c for c in self.checks if c["level"] == "block" and c["id"] not in self.confirmations]
        if unresolved:
            raise UiError("还有 block 级问题没有确认，不能开始分析")
        self.log = []
        self.error = None
        self.status = "running"
        self.out = Path("out/ui") / self.id
        self.cancelled.clear()
        request = self._request(dry_run=False, report=True)
        self._thread = threading.Thread(target=self._run, args=(request,), daemon=True, name=f"jd-ui-{self.id}")
        self._thread.start()
        return self.progress()

    def cancel(self) -> dict[str, Any]:
        """Ask the run to stop at the next phase boundary."""
        if self.status != "running":
            raise UiError("现在没有在跑的分析")
        self.cancelled.set()
        return self.progress()

    def _run(self, request: AnalysisRequest) -> None:
        started = time.perf_counter()
        request.progress = self._stage
        request.cancel = self.cancelled
        try:
            result = analyze(request)
        except Cancelled:
            shutil.rmtree(self.out, ignore_errors=True)
            with self._lock:
                self.log.append("已取消，没有生成结果")
                self.error = "已取消"
                self.status = "error"
            return
        except Exception as exc:
            self.error = str(exc)
            self.status = "error"
            return
        with self._lock:
            self.log.extend(f"{line}" for line in _log_of(result))
            self.result = {
                "facts_hash": result.manifest["facts_hash"],
                "bundle_hash": result.manifest.get("bundle_hash"),
                "archive": str(result.archive) if result.archive else None,
                "reports": [p.name for p in result.reports],
                "charts": len(result.charts),
                "seconds": round(time.perf_counter() - started, 2),
                "headline": _headline(result.facts),
                "attention": [c["id"] for c in result.facts.get("checks") or [] if c["level"] in ("warn", "block")],
            }
            self.status = "done"

    def _stage(self, message: str) -> None:
        """Called by the pipeline between phases; appended to the on-screen log."""
        with self._lock:
            self.log.append(message)

    def progress(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "log": list(self.log),
            "error": self.error,
            "result": self.result,
            "done": self.status in ("done", "error"),
        }

    def _request(self, *, dry_run: bool, report: bool) -> AnalysisRequest:
        periods = parse_periods(self.periods) if self.periods else periods_from_filenames(list(self.files["sales"]))
        return AnalysisRequest(
            sales=list(self.files["sales"]),
            aftersales=list(self.files["aftersales"]),
            traffic=list(self.files["traffic"]),
            periods=periods,
            out=self.out,
            locale=self.locale,
            locales=self.locales,
            password=self.password,
            dry_run=dry_run,
            report=report,
            overrides=dict(self.overrides),
            confirmations=dict(self.confirmations),
            column_overrides={name: dict(fields) for name, fields in self.column_overrides.items()},
        )


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _infer_periods(paths: list[Path]) -> list[str]:
    """Turn ``sales_<start>_<end>.xlsx`` names into non-overlapping periods.

    The exports overlap on purpose (a shop downloads "up to today" every month),
    so the later file owns the shared day: P1 ends the day before P2 starts.
    A user can always type the windows themselves.
    """
    from datetime import date, timedelta

    windows = sorted(
        {window for path in paths if (window := filename_window(path.name))}
    )
    if not windows:
        return []
    out: list[str] = []
    for index, (start, end) in enumerate(windows):
        if index + 1 < len(windows):
            next_start = date.fromisoformat(windows[index + 1][0])
            end = (next_start - timedelta(days=1)).isoformat()
        out.append(f"P{index + 1}={start}:{end}")
    return out


def _encodings(profile: Profile | None) -> list[str]:
    profile = profile or Profile.load()
    return [str(e) for e in (profile.ingest.get("encodings") or ["utf-8"])]


def _open_files(session: Session) -> tuple[set[str], list[str]]:
    """Read every uploaded file once; return the ones that opened and why not.

    Validation on the first sales file alone is not enough: a shop can password
    one export and leave the rest plain, and the person typing needs to know
    which file the password actually opened.
    """
    profile = Profile.load()
    opened: set[str] = set()
    failures: list[str] = []
    for slot, paths in session.files.items():
        for path in paths:
            try:
                read_table(
                    path,
                    slot=slot,
                    aliases=profile.aliases(slot),
                    encodings=_encodings(profile),
                    password=session.password,
                    header_row=session.header_rows.get(path.name),
                )
                opened.add(path.name)
            except (PasswordRequired, DecryptionError):
                raise
            except Exception as exc:  # a plain format problem, not a password problem
                failures.append(f"{path.name}：{exc}")
    return opened, failures


def _reason(exc: Exception) -> str:
    """One sentence a person can act on, without leaking the password."""
    text = str(exc)
    lowered = text.lower()
    if isinstance(exc, PasswordRequired):
        return "文件需要密码，但这次没有读到密码"
    if "password" in lowered or "invalid" in lowered or "crypt" in lowered:
        return "密码不对，或者这个文件不是用这个密码导出的"
    return text


def _load(session: Session, slot: str) -> RawTable:
    profile = Profile.load()
    return read_table(
        session.files[slot][0],
        slot=slot,
        aliases=profile.aliases(slot),
        encodings=_encodings(profile),
        password=session.password,
        header_row=session.header_rows.get(session.files[slot][0].name),
    )


def _variant(profile: Profile, name: Any) -> str | None:
    """One code path for the preview and the bundle.

    The preview used to re-implement the regex here, so the mapping screen said
    "未识别" for titles the report recognised.  Both now ask the same extractor.
    """
    config = (profile.section("dimensions", default={}) or {}).get("variant") or {}
    return _variant_of(name if isinstance(name, str) else None, config)


def _brand(profile: Profile, name: Any) -> str | None:
    config = (profile.section("dimensions", default={}) or {}).get("brand") or {}
    return _brand_of(name if isinstance(name, str) else None, config)


_CHECK_TITLES = {
    "trap.encrypted_file": "文件是加密的",
    "trap.header_offset": "表头不在第一行",
    "trap.dup_day_across_files": "跨文件重叠的那一天",
    "trap.numeric_with_text": "数字里带着文字",
    "trap.deleted_status_prefix": "带“删除”前缀的行",
    "trap.multi_sku_amount_dup": "同一订单多行、金额重复",
    "privacy.pii_column": "隐私列",
    "trap.aftersales_right_censor": "售后被右截断",
    "aftersales.orphan_services": "售后单找不到对应订单",
    "aftersales.duplicate_services": "售后单号重复",
    "trap.comparability": "两期不可直接比",
}


_LABELS = {
    # sales
    "order_id": "订单号",
    "placed_at": "下单时间",
    "paid_at": "付款确认时间",
    "finished_at": "订单完成时间",
    "status": "订单状态",
    "source": "订单来源",
    "invoice_type": "发票类型",
    "sku_id": "商品ID",
    "sku_name": "商品名称",
    "list_price": "京东价",
    "qty": "订购数量",
    "order_amount": "订单金额",
    "freight": "运费金额",
    "merchant_recv": "商家应收",
    "payable": "应付金额",
    "buyer_account": "下单账号",
    # aftersales
    "service_id": "服务单号",
    "applied_at": "售后申请时间",
    "audited_at": "审核时间",
    "merchant_received_at": "商家收货时间",
    "picked_at": "取件时间",
    "as_status": "售后状态",
    "expectation": "客户期望",
    "reason_l1": "一级原因",
    "reason_l2": "二级原因",
    "return_method": "返回方式",
    "audit_result": "审核结果",
    "process_result": "处理结果",
    "auto_audit_type": "自动审核类型",
    "flash_refund": "是否闪退",
    "outbound_status": "出库状态",
    "goods_amount": "商品金额",
    "refund_amount": "退款金额",
    "province": "省",
    "city": "市",
    # traffic
    "date": "日期",
    "visitors": "访客数",
    "page_views": "浏览量",
    "cart_adds": "加购件数",
    "paying_buyers": "支付买家数",
}


def _label(slot: str, name: str) -> str:
    return _LABELS.get(name, name)


def _log_of(result) -> list[str]:
    return [f"facts {result.manifest['facts_hash'][:12]}", f"bundle {result.out}"]


def _headline(facts: dict[str, Any]) -> dict[str, Any]:
    periods = [p["id"] for p in facts.get("periods") or []]
    if not periods:
        return {}
    current = periods[-1]
    sales = (facts.get("metrics") or {}).get(current, {}).get("sales", {})
    after = (facts.get("aftersales") or {}).get(current, {})
    def money(value: float | None) -> dict[str, str]:
        if value is None:
            return {"text": "—", "tone": ""}
        return {"text": f"{value:,.2f} 元", "tone": ""}

    def number(value: float | None) -> dict[str, str]:
        return {"text": "—" if value is None else f"{value:,.0f}", "tone": ""}

    def rate(value: float | None) -> dict[str, str]:
        return {"text": "—" if value is None else f"{value * 100:.1f}%", "tone": ""}

    return {
        f"{current} GMV": money(sales.get("gmv")),
        "订单数": number(sales.get("orders")),
        "客单价": money(sales.get("aov")),
        "售后率": rate(after.get("as_rate")),
        "买家数": number(sales.get("buyers")),
    }
