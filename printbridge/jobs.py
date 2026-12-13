"""صف چاپ: پذیرش، پردازش و پیگیری کارها."""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from .platform_base import JobCanceled, PrinterBackend, PrintError
from .render import render_document

logger = logging.getLogger("printbridge.jobs")


def _log(msg: str) -> None:
    """ثبت گذار وضعیت کارها — در ویندوز در لاگ میدانیِ مشترک هم می‌نویسد."""
    logger.info(msg)
    if sys.platform == "win32":
        try:
            from .platform_win import WindowsBackend

            WindowsBackend._log_line(f"JOB {msg}")
        except Exception:  # noqa: BLE001
            pass

# وضعیت‌های کار (IPP job-state): 3=pending 4=pending-held 5=processing
# 9=completed 8=aborted 7=canceled
STATE_HELD = "held"
STATE_QUEUED = "queued"
STATE_PRINTING = "printing"
STATE_DONE = "done"
STATE_ERROR = "error"
STATE_CANCELED = "canceled"

IPP_JOB_STATE = {
    STATE_HELD: 4,
    STATE_QUEUED: 3,
    STATE_PRINTING: 5,
    STATE_DONE: 9,
    STATE_ERROR: 8,
    STATE_CANCELED: 7,
}

TERMINAL_STATES = {STATE_DONE, STATE_ERROR, STATE_CANCELED}


@dataclass
class Job:
    id: int
    printer: str
    filename: str
    source: str  # web | ipp
    doc_format: str = ""
    quality: str = "normal"
    status: str = STATE_QUEUED
    error: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    finished_at: float = 0.0
    pages_total: int = 0
    pages_done: int = 0
    job_name: str = ""
    user: str = ""
    media: str = ""
    copies: int = 1
    size_bytes: int = 0
    data: Optional[bytes] = field(default=None, repr=False)

    @property
    def ipp_state(self) -> int:
        return IPP_JOB_STATE.get(self.status, 3)

    @property
    def state_reasons(self) -> str:
        if self.status == STATE_CANCELED:
            return "job-canceled-by-user"
        if self.status == STATE_ERROR:
            return "aborted-unavailable"
        return "none"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "printer": self.printer,
            "filename": self.filename,
            "source": self.source,
            "status": self.status,
            "error": self.error,
            "created_at": self.created_at,
            "pages_total": self.pages_total,
            "pages_done": self.pages_done,
            "job_name": self.job_name or self.filename,
        }


class JobManager:
    # مهلت بدون پیشرفت: اگر درایور پرینتر گیر کند (مثلاً دیالوگ پنهان)،
    # کار با خطا تمام می‌شود تا صف و گوشی معطل نمانند
    NO_PROGRESS_TIMEOUT = 120.0

    def __init__(self, backend: PrinterBackend, max_upload_bytes: int = 100 * 1024 * 1024):
        self.backend = backend
        self.max_upload_bytes = max_upload_bytes
        self._jobs: dict[int, Job] = {}
        self._order: list[int] = []
        self._queue: "queue.Queue[Optional[Job]]" = queue.Queue()
        self._lock = threading.RLock()
        self._next_id = 1
        self._cancel_events: dict[int, threading.Event] = {}
        self._thread: Optional[threading.Thread] = None
        self._stopping = False

    # ---------- چرخه‌ی حیات ----------

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stopping = False
        self._thread = threading.Thread(target=self._worker, name="print-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stopping = True
        self._queue.put(None)
        if self._thread:
            self._thread.join(timeout=timeout)
            self._thread = None

    # ---------- عملیات ----------

    def submit(
        self,
        printer: str,
        data: bytes,
        filename: str,
        doc_format: Optional[str] = None,
        quality: str = "normal",
        source: str = "web",
        user: str = "",
        media: str = "",
        job_name: str = "",
        copies: int = 1,
    ) -> Job:
        if len(data) > self.max_upload_bytes:
            raise PrintError("حجم فایل بیش از حد مجاز است")
        self._check_printer(printer)
        with self._lock:
            job = Job(
                id=self._next_id,
                printer=printer,
                filename=filename or "document",
                source=source,
                doc_format=doc_format or "",
                quality=quality if quality in ("draft", "normal", "high") else "normal",
                user=user,
                media=media,
                copies=max(1, min(int(copies or 1), 99)),
                size_bytes=len(data),
                job_name=job_name or filename or "document",
                data=bytes(data),
            )
            self._next_id += 1
            self._register(job)
        self._queue.put(job)
        _log(f"job={job.id} queued source={source} printer={printer}")
        return job

    def create(
        self,
        printer: str,
        filename: str = "document",
        doc_format: str = "",
        quality: str = "normal",
        source: str = "ipp",
        user: str = "",
        media: str = "",
        job_name: str = "",
        copies: int = 1,
    ) -> Job:
        """ایجاد کار بدون سند (منتظر Send-Document)."""
        self._check_printer(printer)
        with self._lock:
            job = Job(
                id=self._next_id,
                printer=printer,
                filename=filename or "document",
                source=source,
                doc_format=doc_format,
                quality=quality if quality in ("draft", "normal", "high") else "normal",
                user=user,
                media=media,
                copies=max(1, min(int(copies or 1), 99)),
                job_name=job_name or filename,
                status=STATE_HELD,
            )
            self._next_id += 1
            self._register(job)
        return job

    def attach_document(
        self, job_id: int, data: bytes, doc_format: Optional[str] = None
    ) -> Job:
        """سند را به کارِ Create-Job متصل و آن را در صف می‌گذارد."""
        if len(data) > self.max_upload_bytes:
            raise PrintError("حجم فایل بیش از حد مجاز است")
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise PrintError("کار پیدا نشد")
            if job.status not in (STATE_HELD,):
                raise PrintError("کار قابل دریافت سند نیست")
            job.data = bytes(data)
            job.size_bytes = len(data)
            if doc_format:
                job.doc_format = doc_format
            if not job.filename or job.filename == "document":
                job.filename = job.job_name or "document"
            job.status = STATE_QUEUED
        self._queue.put(job)
        return job

    def _check_printer(self, printer: str) -> None:
        printers = self.backend.list_printers()
        if any(p.name == printer and p.ok for p in printers):
            return
        if any(p.name == printer for p in printers):
            raise PrintError(f"پرینتر «{printer}» آفلاین است")
        raise PrintError(f"پرینتر «{printer}» پیدا نشد")

    def _register(self, job: Job) -> None:
        self._jobs[job.id] = job
        self._order.append(job.id)
        # نگه‌داشتن تاریخچه‌ی معقول
        while len(self._order) > 200:
            old = self._order.pop(0)
            old_job = self._jobs.get(old)
            if old_job and old_job.status in TERMINAL_STATES:
                self._jobs.pop(old, None)

    def cancel(self, job_id: int) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status in TERMINAL_STATES:
                return False
            if job.status in (STATE_QUEUED, STATE_HELD):
                job.status = STATE_CANCELED
                job.finished_at = time.time()
                job.data = None
                return True
            event = self._cancel_events.get(job_id)
            if event:
                event.set()
            return True

    def get(self, job_id: int) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def list_jobs(self, limit: int = 100) -> list[Job]:
        with self._lock:
            ids = list(reversed(self._order[-limit:]))
            return [self._jobs[i] for i in ids if i in self._jobs]

    def active_count(self) -> int:
        with self._lock:
            return sum(
                1 for j in self._jobs.values() if j.status in (STATE_QUEUED, STATE_PRINTING)
            )

    def printing_now(self) -> Optional[str]:
        """نام پرینتری که الان مشغول چاپ است (برای printer-state)."""
        with self._lock:
            for j in self._jobs.values():
                if j.status == STATE_PRINTING:
                    return j.printer
        return None

    # ---------- کارگر ----------

    def _worker(self) -> None:
        while True:
            job = self._queue.get()
            if job is None or self._stopping:
                if job is not None:
                    job.status = STATE_CANCELED
                    job.finished_at = time.time()
                if self._stopping:
                    return
                continue
            if job.status == STATE_CANCELED:  # لغو شده قبل از شروع
                continue
            # هیچ خطایی از _run_job نباید کارگر را بکشد؛ وگرنه همین کار و هم
            # همهٔ کارهای بعدی برای همیشه در «در صف/در حال چاپ» می‌مانند
            try:
                self._run_job(job)
            except Exception as exc:  # noqa: BLE001
                logger.exception("کارگر: _run_job برای کار %s شکست خورد", job.id)
                _log(f"WORKER-CRASH job={job.id} err={exc!r}")
                with self._lock:
                    if job.status not in TERMINAL_STATES:
                        job.status = STATE_ERROR
                        job.error = f"خطای پردازش صف چاپ: {exc}"
                        job.finished_at = time.time()

    def _run_job(self, job: Job) -> None:
        cancel_event = threading.Event()
        with self._lock:
            if job.status == STATE_CANCELED:
                job.data = None
                return
            job.status = STATE_PRINTING
            job.started_at = time.time()
            self._cancel_events[job.id] = cancel_event
        _log(f"job={job.id} printing printer={job.printer}")

        last_progress = [time.time()]
        outcome: dict = {}

        def on_progress(done: int, total: int) -> None:
            last_progress[0] = time.time()
            with self._lock:
                job.pages_done = done
                job.pages_total = total

        def work() -> None:
            try:
                data = job.data or b""
                job.data = None  # آزاد کردن حافظه
                fmt, pages = render_document(data, job.doc_format, job.quality)
                with self._lock:
                    job.doc_format = fmt
                self.backend.print_pages(
                    job.printer,
                    pages,
                    job.job_name or job.filename,
                    cancel_event,
                    progress=on_progress,
                    media=job.media or None,
                    copies=job.copies,
                )
                outcome["status"] = STATE_DONE
            except JobCanceled:
                outcome["status"] = STATE_CANCELED
            except PrintError as exc:
                outcome["status"] = STATE_ERROR
                outcome["error"] = str(exc)
            except Exception as exc:  # noqa: BLE001 — هر خطای غیرمنتظره
                outcome["status"] = STATE_ERROR
                outcome["error"] = f"خطای غیرمنتظره: {exc}"

        # اجرا در نخ جدا: اگر درایور پرینتر گیر کند (دیالوگ پنهان و ...)، این نخ
        # پس از مهلت بدون پیشرفت کار را با خطا تمام می‌کند و صف به کار می‌افتد
        printer_thread = threading.Thread(
            target=work, name=f"print-job-{job.id}", daemon=True
        )
        printer_thread.start()

        timed_out = False
        while printer_thread.is_alive():
            printer_thread.join(timeout=0.5)
            if self._stopping:
                break
            if time.time() - last_progress[0] > self.NO_PROGRESS_TIMEOUT:
                timed_out = True
                cancel_event.set()
                break

        with self._lock:
            if timed_out:
                job.status = STATE_ERROR
                job.error = (
                    "چاپ بیش از ۲ دقیقه بدون پیشرفت ماند؛ "
                    "احتمالاً دیالوگ پنهان درایور پرینتر باز شده است"
                )
                job.finished_at = time.time()
            elif not printer_thread.is_alive():
                # نخ چاپ تمام شده ⇒ نتیجه قطعی است (حتی هنگام خاموش‌شدن)
                job.status = outcome.get("status", STATE_ERROR)
                if outcome.get("error"):
                    job.error = outcome["error"]
                job.finished_at = time.time()
            self._cancel_events.pop(job.id, None)
        _log(
            f"job={job.id} {job.status}"
            + (f" err={job.error}" if job.error else "")
        )
