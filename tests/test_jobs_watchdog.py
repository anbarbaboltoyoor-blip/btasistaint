"""تست مهلت بدون پیشرفت و رد پرینتر آفلاین در صف چاپ."""

import threading
import time

import pytest

from printbridge.jobs import JobManager
from printbridge.platform_base import PrintError
from printbridge.platform_stub import StubBackend


def test_submit_offline_printer_rejected(tmp_path):
    backend = StubBackend(tmp_path / "out")
    jobs = JobManager(backend)
    with pytest.raises(PrintError) as exc:
        jobs.submit("Old-Laser (ساختگی)", b"x", "a.txt")
    assert "آفلاین" in str(exc.value)


def test_submit_unknown_printer_rejected(tmp_path):
    backend = StubBackend(tmp_path / "out")
    jobs = JobManager(backend)
    with pytest.raises(PrintError) as exc:
        jobs.submit("NoSuch Printer", b"x", "a.txt")
    assert "پیدا نشد" in str(exc.value)


class _HangingBackend(StubBackend):
    """پرینتری که تا آزادشدن بی‌نهایت گیر می‌کند (شبیه‌سازی دیالوگ درایور)."""

    def __init__(self, output_dir):
        super().__init__(output_dir)
        self.release = threading.Event()

    def print_pages(self, *args, **kwargs):
        self.release.wait(timeout=15)
        return super().print_pages(*args, **kwargs)


def test_watchdog_ends_stuck_job(tmp_path, monkeypatch):
    monkeypatch.setattr(JobManager, "NO_PROGRESS_TIMEOUT", 0.5)
    backend = _HangingBackend(tmp_path / "out")
    jobs = JobManager(backend)
    jobs.start()
    try:
        job = jobs.submit(
            "PDF-Writer (ساختگی)",
            "سلام دنیا".encode("utf-8"),
            "a.txt",
            doc_format="text/plain",
        )
        deadline = time.time() + 6
        while time.time() < deadline and job.status not in ("error", "done", "canceled"):
            time.sleep(0.05)
        assert job.status == "error"
        assert "پیشرفت" in job.error or "دیالوگ" in job.error
        # بعد از آزاد شدن نخ گیرکرده، نباید وضعیت را به done برگرداند
        backend.release.set()
        time.sleep(0.3)
        assert job.status == "error"
    finally:
        backend.release.set()
        jobs.stop()


def test_normal_job_still_completes(tmp_path):
    backend = StubBackend(tmp_path / "out")
    jobs = JobManager(backend)
    jobs.start()
    try:
        job = jobs.submit(
            "PDF-Writer (ساختگی)",
            "متن ساده".encode("utf-8"),
            "a.txt",
            doc_format="text/plain",
        )
        deadline = time.time() + 10
        while time.time() < deadline and job.status not in ("error", "done", "canceled"):
            time.sleep(0.05)
        assert job.status == "done"
    finally:
        jobs.stop()
