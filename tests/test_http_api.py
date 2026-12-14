"""تست سرور HTTP: رابط موبایل، API و IPP روی HTTP."""

import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest
from PIL import Image

from printbridge.ipp.codec import Op, ResponseBuilder, VT, GRP_OPERATION, parse_message
from printbridge.ipp.ops import IppHandler
from printbridge.jobs import JobManager
from printbridge.platform_stub import StubBackend
from printbridge.web.httpd import HttpServer, ServerContext


def tiny_png() -> bytes:
    img = Image.new("RGB", (30, 30), (10, 120, 200))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture(scope="module")
def server():
    backend = StubBackend("/tmp/printbridge-test-out")
    jobs = JobManager(backend, max_upload_bytes=10 * 1024 * 1024)
    jobs.start()
    ipp = IppHandler(jobs, backend, host_provider=lambda: ("testhost", "127.0.0.1", 0))
    ctx = ServerContext(
        jobs=jobs,
        backend=backend,
        ipp_handler=ipp,
        host_provider=lambda: ("testhost", "127.0.0.1", 0),
        urls_provider=lambda: ["http://127.0.0.1"],
        mdns_provider=lambda: {"enabled": False, "available": False},
    )
    http = HttpServer(ctx, port=0, bind="127.0.0.1")
    assert http.start(), http.error
    yield http, jobs, backend
    http.stop()
    jobs.stop()


def base(server):
    http = server[0] if isinstance(server, tuple) else server
    return f"http://127.0.0.1:{http.port}"


def get(server, path):
    try:
        with urllib.request.urlopen(base(server) + path, timeout=5) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read()


def post(server, path, data=b"", headers=None, timeout=10):
    req = urllib.request.Request(
        base(server) + path, data=data, headers=headers or {}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read()


class TestUiAndStatic:
    def test_index(self, server):
        status, ctype, body = get(server, "/")
        assert status == 200
        assert "text/html" in ctype
        assert "پرینت‌بریج".encode("utf-8") in body

    def test_css(self, server):
        status, ctype, body = get(server, "/static/style.css")
        assert status == 200 and "text/css" in ctype
        assert b".printer" in body

    def test_js(self, server):
        status, ctype, body = get(server, "/static/app.js")
        assert status == 200
        assert b"loadPrinters" in body

    def test_traversal_blocked(self, server):
        status, ctype, body = get(server, "/static/../httpd.py")
        # یا 404 برمی‌گردد یا (در صورت resolve) نباید محتوای منبع لو برود
        assert status == 404 or b"class HttpServer" not in body

    def test_404(self, server):
        status, _, _ = get(server, "/nope")
        assert status == 404


class TestApi:
    def test_status(self, server):
        status, _, body = get(server, "/api/status")
        data = json.loads(body)
        assert status == 200
        assert data["version"]
        assert data["ipp_uri"].startswith("ipp://")

    def test_printers(self, server):
        status, _, body = get(server, "/api/printers")
        data = json.loads(body)
        assert status == 200
        assert len(data["printers"]) >= 2
        assert any(p["is_default"] for p in data["printers"])

    def test_print_file_flow(self, server):
        http, jobs, backend = server
        printer = backend.list_printers()[0].name
        q = urllib.parse.urlencode(
            {"printer": printer, "filename": "test.png", "quality": "normal"}
        )
        status, _, body = post(
            server,
            "/api/print?" + q,
            data=tiny_png(),
            headers={"Content-Type": "image/png"},
        )
        assert status == 202
        job_id = json.loads(body)["job_id"]

        # تا اتمام صبر کن
        deadline = time.time() + 10
        while time.time() < deadline:
            job = jobs.get(job_id)
            if job.status in ("done", "error", "canceled"):
                break
            time.sleep(0.05)
        assert jobs.get(job_id).status == "done"

        status, _, body = get(server, "/api/jobs")
        data = json.loads(body)
        assert any(j["id"] == job_id and j["status"] == "done" for j in data["jobs"])

    def test_print_text_flow(self, server):
        http, jobs, backend = server
        printer = backend.list_printers()[0].name
        payload = json.dumps(
            {"printer": printer, "text": "سلام دنیا!\nHello world", "quality": "draft"}
        ).encode("utf-8")
        status, _, body = post(
            server,
            "/api/print-text",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        assert status == 202
        job_id = json.loads(body)["job_id"]
        deadline = time.time() + 10
        while time.time() < deadline:
            if jobs.get(job_id).status in ("done", "error"):
                break
            time.sleep(0.05)
        job = jobs.get(job_id)
        assert job.status == "done", job.error
        # stub باید صفحه‌ای ذخیره کرده باشد
        pages = list(backend.output_dir.rglob("page-*.png"))
        assert pages, "متن چاپ‌نشده"

    def test_print_unknown_printer(self, server):
        q = urllib.parse.urlencode({"printer": "DOES-NOT-EXIST", "filename": "x.png"})
        status, _, body = post(
            server, "/api/print?" + q, data=tiny_png(), headers={"Content-Type": "image/png"}
        )
        assert status == 400
        assert "پیدا نشد" in json.loads(body)["error"]

    def test_cancel_unknown_job(self, server):
        status, _, _ = post(server, "/api/jobs/99999/cancel")
        assert status == 404


class TestIppOverHttp:
    def _ipp_request(self, op, data=b""):
        b = ResponseBuilder((2, 0), 1, op)
        b.start_group(GRP_OPERATION)
        b.add("attributes-charset", "utf-8", VT.CHARSET)
        b.add("attributes-natural-language", "en", VT.NATURAL_LANGUAGE)
        if op in (Op.PRINT_JOB, Op.VALIDATE_JOB):
            b.add("printer-uri", "ipp://127.0.0.1/ipp/print", VT.URI)
            b.add("document-format", "image/png", VT.MIME_MEDIA_TYPE)
        return b.to_bytes() + data

    def test_get_printer_attributes_via_http(self, server):
        status, ctype, body = post(
            server,
            "/ipp/print",
            data=self._ipp_request(Op.GET_PRINTER_ATTRIBUTES),
            headers={"Content-Type": "application/ipp"},
        )
        assert status == 200
        assert "application/ipp" in ctype
        resp = parse_message(body)
        assert resp.code == 0x0000
        assert resp.group(0x04) is not None

    def test_print_job_via_http(self, server):
        http, jobs, backend = server
        status, _, body = post(
            server,
            "/ipp/print",
            data=self._ipp_request(Op.PRINT_JOB, tiny_png()),
            headers={"Content-Type": "application/ipp"},
        )
        assert status == 200
        resp = parse_message(body)
        assert resp.code == 0x0000
        job_id = resp.group(0x02).get("job-id").value
        deadline = time.time() + 10
        while time.time() < deadline:
            if jobs.get(job_id).status in ("done", "error"):
                break
            time.sleep(0.05)
        assert jobs.get(job_id).status == "done"

    def test_ipp_on_job_uri_path(self, server):
        """POST به مسیر job-uri (بدون /ipp) هم باید IPP باشد."""
        status, ctype, body = post(
            server,
            "/job/1",
            data=self._ipp_request(Op.GET_JOB_ATTRIBUTES)
            ,  # job-id ندارد → 404 داخلی
            headers={"Content-Type": "application/ipp"},
        )
        # بدون job-id → client-error-not-found
        assert status == 200
        resp = parse_message(body)
        assert resp.code == 0x0406

    def test_ipp_android_completion_handshake(self, server):
        """دست‌دادن تکمیل دقیقاً مثل اسپولر اندروید:
        Print-Job ← پایان چاپ ← Get-Job-Attributes با job-uri (مسیر /job/N)
        ← job-state=completed(9) ← Get-Jobs (not-completed) خالی."""
        http, jobs, backend = server
        status, _, body = post(
            server,
            "/ipp/print",
            data=self._ipp_request(Op.PRINT_JOB, tiny_png()),
            headers={"Content-Type": "application/ipp"},
        )
        assert status == 200
        resp = parse_message(body)
        assert resp.code == 0x0000
        jg = resp.group(0x02)
        job_id = jg.get("job-id").value
        job_uri = jg.get("job-uri").value
        assert job_uri.startswith("ipp://")

        # صبر تا پایان چاپ
        deadline = time.time() + 10
        while time.time() < deadline and jobs.get(job_id).status not in (
            "done",
            "error",
        ):
            time.sleep(0.05)
        assert jobs.get(job_id).status == "done"

        # ۱) Get-Job-Attributes از طریق همان job-uri (مسیر /job/N)
        path = re.sub(r"^ipp://[^/]+", "", job_uri) or "/ipp/print"
        b = ResponseBuilder((2, 0), 2, Op.GET_JOB_ATTRIBUTES)
        b.start_group(GRP_OPERATION)
        b.add("attributes-charset", "utf-8", VT.CHARSET)
        b.add("attributes-natural-language", "en", VT.NATURAL_LANGUAGE)
        b.add("job-uri", job_uri, VT.URI)
        status, _, body = post(
            server,
            path,
            data=b.to_bytes(),
            headers={"Content-Type": "application/ipp"},
        )
        assert status == 200
        resp = parse_message(body)
        assert resp.code == 0x0000
        jg = resp.group(0x02)
        assert jg is not None
        assert jg.get("job-state").value == 9  # completed
        assert jg.get("time-at-completed").value > 0

        # ۲) Get-Jobs با which-jobs پیش‌فرض (not-completed) نباید کار را
        # برگرداند — اندروید با ناپدیدشدن یا state=9 کار را تمام می‌بیند
        b = ResponseBuilder((2, 0), 3, Op.GET_JOBS)
        b.start_group(GRP_OPERATION)
        b.add("attributes-charset", "utf-8", VT.CHARSET)
        b.add("attributes-natural-language", "en", VT.NATURAL_LANGUAGE)
        status, _, body = post(
            server,
            "/ipp/print",
            data=b.to_bytes(),
            headers={"Content-Type": "application/ipp"},
        )
        assert status == 200
        resp = parse_message(body)
        assert resp.code == 0x0000
        assert resp.group(0x02) is None  # هیچ کار فعالی باقی نمانده

    def test_ipp_cups_job_uri_forms_and_close_job(self, server):
        """اسپولر اندروید (بستهٔ CUPS) job-uri را با قالب /jobs/<id>
        (نه /job/<id>) می‌سازد و بعد Close-Job (0x003B) می‌فرستند —
        هر دو باید پاسخ درست بگیرند (ریشهٔ باگ «در حال پرینت» ماندن)."""
        http, jobs, backend = server
        status, _, body = post(
            server,
            "/ipp/print",
            data=self._ipp_request(Op.PRINT_JOB, tiny_png()),
            headers={"Content-Type": "application/ipp"},
        )
        assert status == 200
        resp = parse_message(body)
        assert resp.code == 0x0000
        job_id = resp.group(0x02).get("job-id").value

        # ۱) Get-Job-Attributes با job-uri قالب CUPS: .../jobs/<id>
        for form, path in (
            (f"ipp://127.0.0.1:631/jobs/{job_id}", f"/jobs/{job_id}"),
            (f"ipp://127.0.0.1:631/job/{job_id}", f"/job/{job_id}"),
        ):
            b = ResponseBuilder((2, 0), 7, Op.GET_JOB_ATTRIBUTES)
            b.start_group(GRP_OPERATION)
            b.add("attributes-charset", "utf-8", VT.CHARSET)
            b.add("attributes-natural-language", "en", VT.NATURAL_LANGUAGE)
            b.add("job-uri", form, VT.URI)
            status, _, body = post(
                server,
                path,
                data=b.to_bytes(),
                headers={"Content-Type": "application/ipp"},
            )
            assert status == 200
            resp = parse_message(body)
            assert resp.code == 0x0000, form
            assert resp.group(0x02) is not None, form

        # ۲) Close-Job باید successful-ok برگرداند (نه operation-not-supported)
        b = ResponseBuilder((2, 0), 8, Op.CLOSE_JOB)
        b.start_group(GRP_OPERATION)
        b.add("attributes-charset", "utf-8", VT.CHARSET)
        b.add("attributes-natural-language", "en", VT.NATURAL_LANGUAGE)
        b.add("job-uri", f"ipp://127.0.0.1:631/jobs/{job_id}", VT.URI)
        status, _, body = post(
            server,
            f"/jobs/{job_id}",
            data=b.to_bytes(),
            headers={"Content-Type": "application/ipp"},
        )
        assert status == 200
        resp = parse_message(body)
        assert resp.code == 0x0000
        assert resp.group(0x02) is not None
