"""تست یکپارچه‌ی کل برنامه (سرور + صف + IPP + mDNS در صورت امکان)."""

import io
import json
import socket
import struct
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest
from PIL import Image

from printbridge.app import Application, detect_ips
from printbridge.config import Config
from printbridge.ipp.codec import GRP_OPERATION, Op, ResponseBuilder, VT, parse_message
from printbridge.platform_stub import StubBackend


def tiny_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), (30, 30, 200)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def app(tmp_path):
    cfg = Config(
        web_port=0,
        mdns_enabled=False,
        output_dir=str(tmp_path / "out"),
        max_upload_mb=10,
    )
    # حتی روی ویندوز واقعی هم از پرینتر ساختگی استفاده می‌شود
    backend = StubBackend(tmp_path / "out")
    application = Application(cfg, backend=backend)
    assert application.start(), application.last_error
    yield application
    application.stop()


def base_url(app):
    return f"http://127.0.0.1:{app.http.port}"


def get(app, path):
    try:
        with urllib.request.urlopen(base_url(app) + path, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def post(app, path, data=b"", headers=None):
    req = urllib.request.Request(
        base_url(app) + path, data=data, headers=headers or {}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class TestApplication:
    def test_detect_ips(self):
        ips = detect_ips()
        assert ips, "حداقل 127.0.0.1 باید برگردد"
        assert ips[-1] == "127.0.0.1"

    def test_start_and_urls(self, app):
        assert app.running
        urls = app.urls()
        assert urls
        assert all(u.startswith("http://") for u in urls)
        assert app.ipp_uri().startswith("ipp://")

    def test_ui_served(self, app):
        status, body = get(app, "/")
        assert status == 200
        assert "پرینت‌بریج".encode() in body

    def test_end_to_end_print_from_web(self, app):
        printers = app.backend.list_printers()
        printer = printers[0].name
        q = urllib.parse.urlencode(
            {"printer": printer, "filename": "e2e.png", "quality": "normal"}
        )
        status, body = post(
            app, "/api/print?" + q, tiny_png(), {"Content-Type": "image/png"}
        )
        assert status == 202
        job_id = json.loads(body)["job_id"]
        deadline = time.time() + 15
        while time.time() < deadline:
            if app.jobs.get(job_id).status in ("done", "error"):
                break
            time.sleep(0.05)
        job = app.jobs.get(job_id)
        assert job.status == "done", job.error
        # خروجی stub ذخیره شده
        pages = list((app.backend.output_dir).rglob("page-*.png"))
        assert pages

    def test_end_to_end_print_from_ipp(self, app):
        b = ResponseBuilder((2, 0), 7, Op.PRINT_JOB)
        b.start_group(GRP_OPERATION)
        b.add("attributes-charset", "utf-8", VT.CHARSET)
        b.add("attributes-natural-language", "en", VT.NATURAL_LANGUAGE)
        b.add("printer-uri", app.ipp_uri(), VT.URI)
        b.add("job-name", "from-ipp.png", VT.NAME_WO_LANGUAGE)
        b.add("document-format", "image/png", VT.MIME_MEDIA_TYPE)
        raw = b.to_bytes() + tiny_png()

        status, body = post(
            app, "/ipp/print", raw, {"Content-Type": "application/ipp"}
        )
        assert status == 200
        resp = parse_message(body)
        assert resp.code == 0x0000
        job_id = resp.group(0x02).get("job-id").value
        deadline = time.time() + 15
        while time.time() < deadline:
            if app.jobs.get(job_id).status in ("done", "error"):
                break
            time.sleep(0.05)
        assert app.jobs.get(job_id).status == "done"

    def test_status_endpoint(self, app):
        status, body = get(app, "/api/status")
        data = json.loads(body)
        assert status == 200
        assert data["mdns"]["enabled"] is False
        assert data["jobs_active"] == 0

    def test_stop_releases_port(self, tmp_path):
        cfg = Config(web_port=0, mdns_enabled=False, output_dir=str(tmp_path / "o"))
        application = Application(cfg, backend=StubBackend(tmp_path / "o"))
        assert application.start()
        port = application.http.port
        application.stop()
        # پورت باید آزاد شده باشد
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", port))
        finally:
            s.close()


class TestMdnsLive:
    def test_live_announce_and_query(self):
        """در صورت امکان شبکه، یک query mDNS واقعی می‌فرستیم."""
        from printbridge.mdns import MdnsResponder, TYPE_PTR, encode_name

        responder = MdnsResponder(
            hostname="livetest", ip="127.0.0.1", port=8630, instance="PrintBridge"
        )
        if not responder.start():
            pytest.skip(f"mDNS در این محیط در دسترس نیست: {responder.error}")
        try:
            # از خودِ رزولور مستقیم استفاده می‌کنیم (پایدارتر از multicast)
            query = (
                struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0)
                + encode_name("_ipp._tcp.local")
                + struct.pack(">HH", TYPE_PTR, 1)
            )
            resp = responder.build_response(query)
            assert resp is not None
            assert struct.unpack(">H", resp[4:6])[0] == 1  # ancount
        finally:
            responder.stop()
