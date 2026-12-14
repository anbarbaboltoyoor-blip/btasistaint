"""پردازش عملیات‌های IPP و ساخت پاسخ — مطابق RFC 8011."""

from __future__ import annotations

import re
import time
from typing import Callable, Optional
from urllib.parse import unquote

from ..jobs import (
    IPP_JOB_STATE,
    STATE_CANCELED,
    STATE_DONE,
    STATE_ERROR,
    STATE_HELD,
    TERMINAL_STATES,
    Job,
    JobManager,
)
from ..platform_base import PrintError, PrinterBackend
from ..render import SUPPORTED_FORMATS, sniff_format
from . import codec
from .codec import (
    GRP_JOB,
    GRP_OPERATION,
    GRP_PRINTER,
    GRP_UNSUPPORTED,
    Attribute,
    IppError,
    Message,
    Op,
    ResponseBuilder,
    Status,
    VT,
    parse_message,
)

SUPPORTED_VERSIONS = {(1, 0), (1, 1), (2, 0)}
SUPPORTED_CHARSETS = {"utf-8", "us-ascii"}
INSTANCE_NAME = "PrintBridge"

# عملیات‌های پشتیبانی‌شده (operations-supported)
SUPPORTED_OPERATIONS = [
    Op.PRINT_JOB,
    Op.VALIDATE_JOB,
    Op.CREATE_JOB,
    Op.SEND_DOCUMENT,
    Op.CANCEL_JOB,
    Op.GET_JOB_ATTRIBUTES,
    Op.GET_JOBS,
    Op.GET_PRINTER_ATTRIBUTES,
    Op.CLOSE_JOB,
]

# نگاشت print-quality (enum) به کیفیت داخلی
QUALITY_BY_ENUM = {3: "draft", 4: "normal", 5: "high"}

# مقادیر قابل قبول صفت‌های قالب چاپ که بررسی می‌شوند
TEMPLATE_CHECKS = {
    "print-quality": lambda v: isinstance(v, int) and v in QUALITY_BY_ENUM,
    "print-color-mode": lambda v: v in ("color", "monochrome"),
    "sides": lambda v: v in ("one-sided",),
}


def _uri_base(uri: Optional[str]) -> Optional[str]:
    if not uri:
        return None
    m = re.match(r"([A-Za-z][A-Za-z0-9+.\-]*)://([^/?#]+)", uri)
    if not m:
        return None
    return f"{m.group(1)}://{m.group(2)}"


class IppHandler:
    """درخواست IPP خام را می‌گیرد و پاسخ خام می‌سازد.

    `host_provider` باید تاپل `(hostname, ip, port)` برگرداند.
    """

    def __init__(
        self,
        jobs: JobManager,
        backend: PrinterBackend,
        host_provider: Callable[[], tuple[str, str, int]],
    ):
        self.jobs = jobs
        self.backend = backend
        self.host_provider = host_provider
        self.started_at = time.time()
        # پرینتری که صف IPP (اندروید) به آن می‌رسد؛ خالی = پرینتر پیش‌فرض ویندوز
        self.target_printer = ""

    # ---------- ورودی ----------

    def handle(self, raw: bytes) -> bytes:
        msg = parse_message(raw)
        version, req_id, op_id = msg.version, msg.request_id, msg.code

        if version not in SUPPORTED_VERSIONS:
            return self._error(version, req_id, Status.SERVER_VERSION_NOT_SUPPORTED)

        charset = msg.op("attributes-charset")
        if charset is None:
            return self._error(version, req_id, Status.CLIENT_BAD_REQUEST)
        charset = str(charset)
        if charset.lower() not in SUPPORTED_CHARSETS:
            return self._error(
                version, req_id, Status.CLIENT_CHARSET_NOT_SUPPORTED, charset="utf-8"
            )
        if msg.op("attributes-natural-language") is None:
            return self._error(version, req_id, Status.CLIENT_BAD_REQUEST, charset=charset)

        try:
            if op_id == Op.GET_PRINTER_ATTRIBUTES:
                return self._get_printer_attributes(msg, charset)
            if op_id == Op.PRINT_JOB:
                return self._print_job(msg, charset)
            if op_id == Op.VALIDATE_JOB:
                return self._validate_job(msg, charset)
            if op_id == Op.CREATE_JOB:
                return self._create_job(msg, charset)
            if op_id == Op.SEND_DOCUMENT:
                return self._send_document(msg, charset)
            if op_id == Op.CANCEL_JOB:
                return self._cancel_job(msg, charset)
            if op_id == Op.GET_JOB_ATTRIBUTES:
                return self._get_job_attributes(msg, charset)
            if op_id == Op.GET_JOBS:
                return self._get_jobs(msg, charset)
            if op_id == Op.CLOSE_JOB:
                return self._close_job(msg, charset)
            return self._error(
                version,
                req_id,
                Status.SERVER_OPERATION_NOT_SUPPORTED,
                charset=charset,
            )
        except IppError:
            return self._error(
                version, req_id, Status.CLIENT_BAD_REQUEST, charset=charset
            )

    # ---------- ابزارها ----------

    def _error(
        self,
        version: tuple[int, int],
        req_id: int,
        status: int,
        charset: str = "utf-8",
        message: Optional[str] = None,
        unsupported: Optional[list[str]] = None,
    ) -> bytes:
        b = ResponseBuilder(version, req_id, status)
        b.start_group(GRP_OPERATION)
        b.add("attributes-charset", charset, VT.CHARSET)
        b.add("attributes-natural-language", "en", VT.NATURAL_LANGUAGE)
        name = message or codec.STATUS_NAMES.get(status)
        if name:
            b.add("status-message", name, VT.TEXT_WO_LANGUAGE)
        if unsupported:
            b.start_group(GRP_UNSUPPORTED)
            for attr_name in unsupported:
                b.add(attr_name, None, VT.UNSUPPORTED)
        return b.to_bytes()

    def _ok(
        self,
        msg: Message,
        charset: str,
        status: int = Status.OK,
        message: Optional[str] = None,
        unsupported: Optional[list[str]] = None,
    ) -> ResponseBuilder:
        b = ResponseBuilder(msg.version, msg.request_id, status)
        b.start_group(GRP_OPERATION)
        b.add("attributes-charset", charset, VT.CHARSET)
        b.add("attributes-natural-language", "en", VT.NATURAL_LANGUAGE)
        if message:
            b.add("status-message", message, VT.TEXT_WO_LANGUAGE)
        if unsupported:
            b.start_group(GRP_UNSUPPORTED)
            for attr_name in unsupported:
                b.add(attr_name, None, VT.UNSUPPORTED)
        return b

    def _printer_uri(self, msg: Message) -> str:
        given = msg.op("printer-uri")
        if isinstance(given, str) and given:
            return given
        _hostname, ip, port = self.host_provider()
        return f"ipp://{ip}:{port}/ipp/print"

    def _job_uri(self, msg: Message, job_id: int) -> str:
        base = _uri_base(self._printer_uri(msg)) or _uri_base(
            f"ipp://{self.host_provider()[1]}:{self.host_provider()[2]}/x"
        )
        # قرارداد CUPS: /jobs/<id> — کلاینت‌های خانوادهٔ CUPS (اسپولر
        # اندروید) همین قالب را برای poll وضعیت می‌سازند
        return f"{base}/jobs/{job_id}"

    def _check_template(self, msg: Message) -> tuple[int, str, str, int, list[str]]:
        """بررسی صفت‌های قالب چاپ.

        خروجی: (quality, media, copies, status, unsupported)
        """
        tg = msg.group(GRP_JOB)
        quality = "normal"
        media = ""
        copies = 1
        unsupported: list[str] = []
        if tg is None:
            return quality, media, copies, Status.OK, unsupported

        quality_attr = tg.get("print-quality")
        if quality_attr is not None:
            value = quality_attr.value
            if isinstance(value, int) and value in QUALITY_BY_ENUM:
                quality = QUALITY_BY_ENUM[value]
            else:
                unsupported.append("print-quality")

        color_attr = tg.get("print-color-mode")
        if color_attr is not None and color_attr.value not in ("color", "monochrome"):
            unsupported.append("print-color-mode")

        sides_attr = tg.get("sides")
        if sides_attr is not None and sides_attr.value != "one-sided":
            unsupported.append("sides")

        copies_attr = tg.get("copies")
        if copies_attr is not None:
            value = copies_attr.value
            if isinstance(value, int) and 1 <= value <= 99:
                copies = value
            else:
                unsupported.append("copies")

        media_attr = tg.get("media")
        if media_attr is not None and media_attr.value:
            media = str(media_attr.value)

        if unsupported:
            fidelity = bool(msg.op("ipp-attribute-fidelity", False))
            status = (
                Status.CLIENT_ATTRS_OR_VALUES_NOT_SUPPORTED if fidelity else Status.OK_IGNORED_OR_SUBSTITUTED
            )
        else:
            status = Status.OK
        return quality, media, copies, status, unsupported

    def _check_document_format(
        self, msg: Message, require_data: bool
    ) -> tuple[Optional[str], Optional[int], Optional[str]]:
        """بررسی قالب سند.

        خروجی: (قالب، خطای status-code در صورت شکست، پیام)
        """
        declared = msg.op("document-format")
        if isinstance(declared, str) and declared:
            declared = declared.lower()
            if declared not in SUPPORTED_FORMATS:
                return None, Status.CLIENT_DOC_FORMAT_NOT_SUPPORTED, declared
        else:
            declared = None

        if require_data:
            data = msg.data or b""
            if not data:
                return None, Status.CLIENT_BAD_REQUEST, "missing document data"
            if declared in (None, "application/octet-stream"):
                if sniff_format(data) is None:
                    return None, Status.CLIENT_DOC_FORMAT_NOT_SUPPORTED, declared or ""
                declared = declared or "application/octet-stream"
        return declared, None, None

    def _compression_ok(self, msg: Message) -> bool:
        compression = msg.op("compression")
        return compression in (None, "", "none")

    # ---------- عملیات‌ها ----------

    def _get_printer_attributes(self, msg: Message, charset: str) -> bytes:
        hostname, ip, port = self.host_provider()
        printer_uri = self._printer_uri(msg)
        printing = self.jobs.printing_now() is not None

        b = self._ok(msg, charset)
        b.start_group(GRP_PRINTER)

        # URIها
        b.add("printer-uri-supported", printer_uri, VT.URI)
        b.add("uri-authentication-supported", "none", VT.KEYWORD)
        b.add("uri-security-supported", "none", VT.KEYWORD)

        # وضعیت
        b.add("printer-is-accepting-jobs", True, VT.BOOLEAN)
        b.add("printer-state", 4 if printing else 3, VT.ENUM)
        b.add("printer-state-reasons", "none", VT.KEYWORD)
        b.add("queued-job-count", self.jobs.active_count(), VT.INTEGER)
        b.add("printer-is-shared", True, VT.BOOLEAN)

        # شناسه (نام پرینتر مقصد از مسیر printer-uri یا پیش‌فرض)
        display_name = self._resolve_printer(msg) or INSTANCE_NAME
        b.add("printer-name", display_name, VT.NAME_WO_LANGUAGE)
        b.add("printer-make-and-model", "PrintBridge Virtual Printer", VT.TEXT_WO_LANGUAGE)
        b.add("printer-location", "LAN", VT.TEXT_WO_LANGUAGE)
        b.add("printer-info", display_name, VT.TEXT_WO_LANGUAGE)
        b.add("printer-up-time", int(time.time() - self.started_at), VT.INTEGER)

        # نسخه‌ها و عملیات
        b.add_all("ipp-versions-supported", ["1.0", "1.1", "2.0"], VT.KEYWORD)
        b.add_all("compression-supported", ["none"], VT.KEYWORD)
        b.add_all("operations-supported", SUPPORTED_OPERATIONS, VT.ENUM)

        # قالب‌های سند
        b.add_all("document-format-supported", SUPPORTED_FORMATS, VT.MIME_MEDIA_TYPE)
        b.add("document-format-default", "application/pdf", VT.MIME_MEDIA_TYPE)

        # زبان/کاراکتر
        b.add_all("generated-natural-language-supported", ["en"], VT.NATURAL_LANGUAGE)

        # قابلیت‌های قالب چاپ (Job Template)
        b.add("pdl-override-supported", "attempted", VT.KEYWORD)
        b.add("color-supported", True, VT.BOOLEAN)
        b.add_all("print-color-mode-supported", ["color", "monochrome"], VT.KEYWORD)
        b.add("print-color-mode-default", "color", VT.KEYWORD)
        b.add_all("print-quality-supported", [3, 4, 5], VT.ENUM)
        b.add("print-quality-default", 4, VT.ENUM)
        b.add_all("sides-supported", ["one-sided"], VT.KEYWORD)
        b.add("sides-default", "one-sided", VT.KEYWORD)
        b.add("copies-supported", (1, 99), VT.RANGE_OF_INTEGER)
        b.add("copies-default", 1, VT.INTEGER)
        b.add_all(
            "media-supported",
            [
                "iso_a4_210x297mm",
                "iso_a5_148x210mm",
                "iso_a6_105x148mm",
                "na_letter_8.5x11in",
                "na_legal_8.5x14in",
                "na_index-4x6in",
            ],
            VT.KEYWORD,
        )
        b.add("media-default", "iso_a4_210x297mm", VT.KEYWORD)
        b.add_all("which-jobs-supported", ["not-completed", "completed"], VT.KEYWORD)

        return b.to_bytes()

    def _job_group(self, b: ResponseBuilder, msg: Message, job: Job) -> None:
        b.start_group(GRP_JOB)
        b.add("job-id", job.id, VT.INTEGER)
        b.add("job-uri", self._job_uri(msg, job.id), VT.URI)
        b.add("job-state", job.ipp_state, VT.ENUM)
        b.add("job-state-reasons", job.state_reasons, VT.KEYWORD)
        b.add("job-name", job.job_name or job.filename, VT.NAME_WO_LANGUAGE)
        b.add("time-at-creation", int(job.created_at), VT.INTEGER)
        if job.started_at:
            b.add("time-at-processing", int(job.started_at), VT.INTEGER)
        if job.finished_at:
            b.add("time-at-completed", int(job.finished_at), VT.INTEGER)
        if job.user:
            b.add("job-originating-user-name", job.user, VT.NAME_WO_LANGUAGE)
        n_docs = 0 if job.status == STATE_HELD else 1
        b.add("number-of-documents", n_docs, VT.INTEGER)
        b.add("job-k-octets", (job.size_bytes + 1023) // 1024, VT.INTEGER)
        if job.pages_done:
            b.add("impressions", job.pages_done, VT.INTEGER)

    def _print_job(self, msg: Message, charset: str) -> bytes:
        if not self._compression_ok(msg):
            return self._error(
                msg.version,
                msg.request_id,
                Status.CLIENT_COMPRESSION_NOT_SUPPORTED,
                charset=charset,
            )
        declared, err, detail = self._check_document_format(msg, require_data=True)
        if err is not None:
            unsupported = ["document-format"] if err == Status.CLIENT_DOC_FORMAT_NOT_SUPPORTED else None
            return self._error(
                msg.version, msg.request_id, err, charset=charset, unsupported=unsupported
            )

        quality, media, copies, status, unsupported = self._check_template(msg)
        if status == Status.CLIENT_ATTRS_OR_VALUES_NOT_SUPPORTED:
            return self._error(
                msg.version,
                msg.request_id,
                status,
                charset=charset,
                unsupported=unsupported,
            )

        printer = self._resolve_printer(msg)
        if printer is None:
            return self._error(
                msg.version, msg.request_id, Status.CLIENT_NOT_FOUND, charset=charset
            )

        if len(msg.data or b"") > self.jobs.max_upload_bytes:
            return self._error(
                msg.version,
                msg.request_id,
                Status.CLIENT_ENTITY_TOO_LARGE,
                charset=charset,
            )

        job_name = msg.op("job-name") or msg.op("document-name") or "document"
        user = msg.op("requesting-user-name") or ""
        try:
            job = self.jobs.submit(
                printer=printer,
                data=msg.data,
                filename=str(msg.op("document-name") or job_name),
                doc_format=declared,
                quality=quality,
                source="ipp",
                user=str(user),
                media=media,
                job_name=str(job_name),
                copies=copies,
            )
        except PrintError as exc:
            return self._error(
                msg.version, msg.request_id, Status.SERVER_BUSY, charset=charset,
                message=str(exc)[:200],
            )

        b = self._ok(msg, charset, status=status, unsupported=unsupported or None)
        if declared:
            b.add("document-format", declared, VT.MIME_MEDIA_TYPE)
        self._job_group(b, msg, job)
        return b.to_bytes()

    def _validate_job(self, msg: Message, charset: str) -> bytes:
        if not self._compression_ok(msg):
            return self._error(
                msg.version,
                msg.request_id,
                Status.CLIENT_COMPRESSION_NOT_SUPPORTED,
                charset=charset,
            )
        declared, err, _ = self._check_document_format(msg, require_data=False)
        if err is not None:
            return self._error(
                msg.version,
                msg.request_id,
                err,
                charset=charset,
                unsupported=["document-format"] if err == Status.CLIENT_DOC_FORMAT_NOT_SUPPORTED else None,
            )
        quality, media, copies, status, unsupported = self._check_template(msg)
        if status == Status.CLIENT_ATTRS_OR_VALUES_NOT_SUPPORTED:
            return self._error(
                msg.version,
                msg.request_id,
                status,
                charset=charset,
                unsupported=unsupported,
            )
        if self._resolve_printer(msg) is None:
            return self._error(
                msg.version, msg.request_id, Status.CLIENT_NOT_FOUND, charset=charset
            )
        return self._ok(msg, charset, status=status, unsupported=unsupported or None).to_bytes()

    def _create_job(self, msg: Message, charset: str) -> bytes:
        quality, media, copies, status, unsupported = self._check_template(msg)
        if status == Status.CLIENT_ATTRS_OR_VALUES_NOT_SUPPORTED:
            return self._error(
                msg.version,
                msg.request_id,
                status,
                charset=charset,
                unsupported=unsupported,
            )
        printer = self._resolve_printer(msg)
        if printer is None:
            return self._error(
                msg.version, msg.request_id, Status.CLIENT_NOT_FOUND, charset=charset
            )
        job_name = msg.op("job-name") or "document"
        user = msg.op("requesting-user-name") or ""
        job = self.jobs.create(
            printer=printer,
            filename=str(msg.op("document-name") or job_name),
            quality=quality,
            source="ipp",
            user=str(user),
            media=media,
            job_name=str(job_name),
            copies=copies,
        )
        b = self._ok(msg, charset, status=status, unsupported=unsupported or None)
        self._job_group(b, msg, job)
        return b.to_bytes()

    def _send_document(self, msg: Message, charset: str) -> bytes:
        job = self._find_job(msg)
        if job is None:
            return self._error(
                msg.version, msg.request_id, Status.CLIENT_NOT_FOUND, charset=charset
            )
        if job.status != STATE_HELD:
            return self._error(
                msg.version, msg.request_id, Status.CLIENT_NOT_POSSIBLE, charset=charset
            )
        if not self._compression_ok(msg):
            return self._error(
                msg.version,
                msg.request_id,
                Status.CLIENT_COMPRESSION_NOT_SUPPORTED,
                charset=charset,
            )
        if len(msg.data or b"") > self.jobs.max_upload_bytes:
            return self._error(
                msg.version,
                msg.request_id,
                Status.CLIENT_ENTITY_TOO_LARGE,
                charset=charset,
            )
        declared, err, _ = self._check_document_format(msg, require_data=True)
        if err is not None:
            return self._error(
                msg.version,
                msg.request_id,
                err,
                charset=charset,
                unsupported=["document-format"] if err == Status.CLIENT_DOC_FORMAT_NOT_SUPPORTED else None,
            )
        try:
            job = self.jobs.attach_document(job.id, msg.data, declared)
        except PrintError as exc:
            return self._error(
                msg.version, msg.request_id, Status.CLIENT_NOT_POSSIBLE,
                charset=charset, message=str(exc)[:200],
            )
        b = self._ok(msg, charset)
        if declared:
            b.add("document-format", declared, VT.MIME_MEDIA_TYPE)
        self._job_group(b, msg, job)
        return b.to_bytes()

    def _cancel_job(self, msg: Message, charset: str) -> bytes:
        job = self._find_job(msg)
        if job is None:
            return self._error(
                msg.version, msg.request_id, Status.CLIENT_NOT_FOUND, charset=charset
            )
        self.jobs.cancel(job.id)
        return self._ok(msg, charset).to_bytes()

    def _get_job_attributes(self, msg: Message, charset: str) -> bytes:
        job = self._find_job(msg)
        if job is None:
            return self._error(
                msg.version, msg.request_id, Status.CLIENT_NOT_FOUND, charset=charset
            )
        b = self._ok(msg, charset)
        self._job_group(b, msg, job)
        return b.to_bytes()

    def _get_jobs(self, msg: Message, charset: str) -> bytes:
        which = str(msg.op("which-jobs") or "not-completed")
        limit = msg.op("limit")
        try:
            limit = int(limit) if limit is not None else 100
        except (TypeError, ValueError):
            limit = 100
        limit = max(1, min(limit, 200))

        jobs = self.jobs.list_jobs(limit=200)
        if which == "not-completed":
            jobs = [j for j in jobs if j.status not in TERMINAL_STATES]
        elif which == "completed":
            jobs = [j for j in jobs if j.status in TERMINAL_STATES]
        jobs = jobs[:limit]

        b = self._ok(msg, charset)
        for job in jobs:
            self._job_group(b, msg, job)
        return b.to_bytes()

    # ---------- کمکی‌ها ----------

    def _resolve_printer(self, msg: Message) -> Optional[str]:
        """نام پرینتر مقصد را برمی‌گرداند (فقط پرینترهای اشتراک‌گذاری‌شده)."""
        printers = [p for p in self.backend.list_printers() if p.ok]
        if not printers:
            return None
        names = {p.name for p in printers}

        # ۱) مسیر printer-uri (هر ورودیِ پرینتر در لیست اندروید):
        #    ipp://host/printers/<name> — نسبت به هدف پیکربندی‌شده مقدم است
        uri = msg.op("printer-uri")
        if isinstance(uri, str):
            m = re.search(r"/printers/([^/?#]+)", uri)
            if m:
                name = unquote(m.group(1))
                return name if name in names else None
        # ۲) نام صریح در درخواست
        for key in ("printer-name", "output-device"):
            given = msg.op(key)
            if isinstance(given, str) and given in names:
                return given
        # ۳) پرینتر هدفِ پیکربندی‌شده (صف اندروید/گزینه کاربر)
        if self.target_printer and self.target_printer in names:
            return self.target_printer
        # ۴) پرینتر پیش‌فرض ویندوز، سپس اولین پرینتر آماده
        default = next((p for p in printers if p.is_default), None)
        return (default or printers[0]).name

    def _find_job(self, msg: Message) -> Optional[Job]:
        job_id = msg.op("job-id")
        if job_id is None:
            job_uri = msg.op("job-uri")
            if isinstance(job_uri, str):
                # هر دو قالب: /jobs/<id> (CUPS — اسپولر اندروید) و /job/<id>
                m = re.search(r"/jobs?/(\d+)", job_uri)
                if m:
                    job_id = int(m.group(1))
        if job_id is None:
            return None
        try:
            return self.jobs.get(int(job_id))
        except (TypeError, ValueError):
            return None

    def _close_job(self, msg: Message, charset: str) -> bytes:
        """Close-Job (0x003B): پایان بستن سند — برای جریان Create-Job/Send.

        سند قبلاً با Send-Document به صف رفته؛ اینجا فقط تأیید می‌دهیم
        (کلاینت‌های CUPSی مثل اسپولر اندروید بدون پاسخ 0x0000 شغل را
        ناتمام فرض می‌کنند).
        """
        job = self._find_job(msg)
        if job is None:
            return self._error(
                msg.version, msg.request_id, Status.CLIENT_NOT_FOUND, charset=charset
            )
        b = self._ok(msg, charset)
        self._job_group(b, msg, job)
        return b.to_bytes()
