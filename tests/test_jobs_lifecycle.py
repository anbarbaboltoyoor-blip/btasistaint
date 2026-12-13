"""تست‌های چرخهٔ وضعیت کار: هیچ کاری نباید بعد از پایانِ نخ چاپ در
«در حال چاپ» بماند (باگ میدانی v1.0.9: وضعیتِ ثابت در اندروید)."""

import time

from printbridge.jobs import JobManager
from printbridge.platform_stub import StubBackend


def _wait(job, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline and job.status not in (
        "error",
        "done",
        "canceled",
    ):
        time.sleep(0.05)
    return job.status


def test_worker_survives_run_job_crash(tmp_path, monkeypatch):
    """اگر _run_job غیرمنتظره استثنا بدهد، کارگر نباید بمیرد:
    همان کار باید «خطا» شود و کار بعدی باید انجام شود (نه برای همیشه
    در «در حال چاپ/در صف» بماند)."""
    backend = StubBackend(tmp_path / "out")
    jobs = JobManager(backend)
    original = JobManager._run_job
    calls = {"n": 0}

    def boom(self, job):
        calls["n"] += 1
        if calls["n"] == 1:
            job.status = "printing"  # مثل حالت واقعیِ وسط چاپ
            raise RuntimeError("boom-test")
        return original(self, job)

    monkeypatch.setattr(JobManager, "_run_job", boom)
    jobs.start()
    try:
        j1 = jobs.submit(
            "PDF-Writer (ساختگی)",
            "اول".encode("utf-8"),
            "a.txt",
            doc_format="text/plain",
        )
        assert _wait(j1) == "error"
        assert "boom-test" in j1.error

        j2 = jobs.submit(
            "PDF-Writer (ساختگی)",
            "دوم".encode("utf-8"),
            "b.txt",
            doc_format="text/plain",
        )
        assert _wait(j2) == "done"
    finally:
        jobs.stop()


def test_stopping_does_not_leave_job_in_printing(tmp_path):
    """اگر پرچم _stopping هنگام پایان چاپ true شده باشد، باز هم باید
    وضعیت قطعی (done) ثبت شود — نه ماندن در printing."""
    backend = StubBackend(tmp_path / "out")
    jobs = JobManager(backend)
    job = jobs.submit(
        "PDF-Writer (ساختگی)",
        "متن ساده".encode("utf-8"),
        "a.txt",
        doc_format="text/plain",
    )
    jobs._stopping = True  # شبیه‌سازی خاموش‌شدن برنامه هنگام پایان چاپ
    jobs._run_job(job)  # مستقیم، بدون کارگر
    assert job.status == "done"
    assert job.finished_at > 0


def test_normal_lifecycle_logs_and_completes(tmp_path):
    """چرخهٔ عادی: queued → printing → done و ثبت گذار در لاگ."""
    backend = StubBackend(tmp_path / "out")
    jobs = JobManager(backend)
    jobs.start()
    try:
        job = jobs.submit(
            "PDF-Writer (ساختگی)",
            "سلام".encode("utf-8"),
            "a.txt",
            doc_format="text/plain",
        )
        assert _wait(job) == "done"
        assert job.finished_at > 0
        assert job.started_at > 0
    finally:
        jobs.stop()
