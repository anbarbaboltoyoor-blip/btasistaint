"""سرور HTTP: رابط موبایل + API + نقطه‌ی ورود IPP."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, unquote, urlparse

from .. import __version__
from ..ipp.codec import IppError
from ..jobs import JobManager
from ..platform_base import PrintError, PrinterBackend

STATIC_DIR = Path(__file__).parent / "static"
MAX_BODY_DEFAULT = 100 * 1024 * 1024

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


class ServerContext:
    """هرچه سرور HTTP لازم دارد."""

    def __init__(
        self,
        jobs: JobManager,
        backend: PrinterBackend,
        ipp_handler,
        host_provider,
        urls_provider,
        mdns_provider=None,
    ):
        self.jobs = jobs
        self.backend = backend
        self.ipp = ipp_handler
        self.host_provider = host_provider  # -> (hostname, ip, port)
        self.urls_provider = urls_provider  # -> list[str]
        self.mdns_provider = mdns_provider or (lambda: {"enabled": False})
        self.started_at = time.time()
        self.max_body = MAX_BODY_DEFAULT


class HttpServer:
    def __init__(self, ctx: ServerContext, port: int, bind: str = "0.0.0.0"):
        self.ctx = ctx
        self.port = port
        self.bind = bind
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.error = ""

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self) -> bool:
        if self.running:
            return True
        try:
            httpd = ThreadingHTTPServer((self.bind, self.port), _Handler)
            httpd.daemon_threads = True
            httpd.ctx = self.ctx  # type: ignore[attr-defined]
        except OSError as exc:
            self.error = str(exc)
            return False
        self._httpd = httpd
        self.port = httpd.server_address[1]  # پورت واقعی (وقتی 0 داده شود)
        self.error = ""
        self._thread = threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.3},
            name="http", daemon=True,
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        httpd, self._httpd = self._httpd, None
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        if self._thread:
            self._thread.join(timeout=3.0)
            self._thread = None


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"PrintBridge/{__version__}"

    # ---------- ابزارها ----------

    @property
    def ctx(self) -> ServerContext:
        return self.server.ctx  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):  # noqa: A003 — بی‌صدا
        pass

    def _send(
        self,
        status: int,
        body: bytes,
        ctype: str = "application/json; charset=utf-8",
        extra: Optional[dict] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except OSError:
                pass

    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": message})

    def _read_body(self) -> Optional[bytes]:
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            data = bytearray()
            while True:
                line = self.rfile.readline(65536).strip()
                if not line:
                    self.close_connection = True
                    return None
                try:
                    size = int(line.split(b";")[0], 16)
                except ValueError:
                    self.close_connection = True
                    return None
                if size == 0:
                    # trailer
                    while True:
                        t = self.rfile.readline(65536)
                        if not t or t in (b"\r\n", b"\n"):
                            break
                    break
                chunk = self.rfile.read(size)
                if len(chunk) != size:
                    self.close_connection = True
                    return None
                data += chunk
                self.rfile.readline(2)  # CRLF
                if len(data) > self.ctx.max_body:
                    self.close_connection = True
                    return None
            return bytes(data)
        length = self.headers.get("Content-Length")
        if length is None:
            return b""
        try:
            n = int(length)
        except ValueError:
            self.close_connection = True
            return None
        if n < 0 or n > self.ctx.max_body:
            # بدنه خوانده نمی‌شود؛ اتصال بسته شود تا هم‌ترازی HTTP به‌هم نریزد
            self.close_connection = True
            return None
        data = self.rfile.read(n)
        if len(data) != n:
            self.close_connection = True
            return None
        return data

    # ---------- متدهای HTTP ----------

    def do_GET(self):  # noqa: N802
        try:
            self._route("GET")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            try:
                self._error(500, f"خطای داخلی: {exc}")
            except Exception:
                pass

    def do_POST(self):  # noqa: N802
        try:
            self._route("POST")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except IppError as exc:
            try:
                self._error(400, f"پیام IPP نامعتبر: {exc}")
            except Exception:
                pass
        except Exception as exc:  # noqa: BLE001
            try:
                self._error(500, f"خطای داخلی: {exc}")
            except Exception:
                pass

    def do_HEAD(self):  # noqa: N802
        try:
            self._route("GET")
        except Exception:
            pass

    # ---------- مسیریابی ----------

    def _route(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()

        is_ipp = (
            method == "POST"
            and (
                ctype == "application/ipp"
                or path.startswith("/ipp")
                or path.startswith("/job")
                or path.startswith("/printers")
            )
        )
        if is_ipp:
            self._handle_ipp()
            return
        if path.startswith("/api/"):
            self._handle_api(method, path, query)
            return
        if path.startswith("/static/"):
            self._handle_static(path[len("/static/") :])
            return
        if path in ("/", "/index.html", "/index"):
            self._handle_index()
            return
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        self._error(404, "پیدا نشد")

    # ---------- پاسخ‌ها ----------

    def _handle_index(self) -> None:
        try:
            html = (STATIC_DIR / "index.html").read_bytes()
        except OSError:
            self._error(500, "ui missing")
            return
        self._send(200, html, "text/html; charset=utf-8")

    def _handle_static(self, name: str) -> None:
        # جلوگیری از directory traversal
        target = (STATIC_DIR / name).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            self._error(404, "پیدا نشد")
            return
        ctype = CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
        self._send(200, target.read_bytes(), ctype)

    def _handle_ipp(self) -> None:
        body = self._read_body()
        if body is None:
            self._error(413, "بدنه بزرگ است")
            return
        if not body:
            self._error(400, "بدنه خالی")
            return
        response = self.ctx.ipp.handle(body)
        self._send(200, response, "application/ipp")

    def _handle_api(self, method: str, path: str, query: dict) -> None:
        ctx = self.ctx
        if method == "GET" and path == "/api/status":
            hostname, ip, port = ctx.host_provider()
            self._json(
                200,
                {
                    "version": __version__,
                    "hostname": hostname,
                    "ip": ip,
                    "port": port,
                    "urls": ctx.urls_provider(),
                    "ipp_uri": f"ipp://{ip}:{port}/ipp/print",
                    "mdns": ctx.mdns_provider(),
                    "uptime": int(time.time() - ctx.started_at),
                    "jobs_active": ctx.jobs.active_count(),
                    "printers": len(ctx.backend.list_printers()),
                },
            )
            return
        if method == "GET" and path == "/api/printers":
            printers = [
                {
                    "name": p.name,
                    "is_default": p.is_default,
                    "status": p.status,
                    "status_text": p.status_text,
                }
                for p in ctx.backend.list_printers()
            ]
            self._json(200, {"printers": printers})
            return
        if method == "GET" and path == "/api/jobs":
            jobs = [j.to_dict() for j in ctx.jobs.list_jobs(limit=50)]
            self._json(200, {"jobs": jobs, "active": ctx.jobs.active_count()})
            return
        if method == "POST" and path == "/api/print":
            self._api_print(query)
            return
        if method == "POST" and path == "/api/print-text":
            self._api_print_text()
            return
        if method == "POST" and path.startswith("/api/jobs/") and path.endswith("/cancel"):
            try:
                job_id = int(path[len("/api/jobs/") : -len("/cancel")])
            except ValueError:
                self._error(400, "شناسه نامعتبر")
                return
            ok = ctx.jobs.cancel(job_id)
            if ok:
                self._json(200, {"ok": True})
            else:
                self._error(404, "کار پیدا نشد یا تمام شده است")
            return
        self._error(404, "پیدا نشد")

    def _api_print(self, query: dict) -> None:
        ctx = self.ctx
        printer = query.get("printer", "")
        filename = query.get("filename", "document")
        fmt = query.get("format", "") or None
        quality = query.get("quality", "normal")
        data = self._read_body()
        if data is None:
            self._error(413, "فایل بزرگ است")
            return
        if not data:
            self._error(400, "فایل خالی است")
            return
        try:
            job = ctx.jobs.submit(
                printer=printer,
                data=data,
                filename=filename,
                doc_format=fmt,
                quality=quality,
                source="web",
                job_name=filename,
            )
        except PrintError as exc:
            self._error(400, str(exc))
            return
        self._json(202, {"job_id": job.id, "status": job.status})

    def _api_print_text(self) -> None:
        ctx = self.ctx
        body = self._read_body()
        if body is None:
            self._error(413, "متن بزرگ است")
            return
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._error(400, "JSON نامعتبر")
            return
        text = str(payload.get("text") or "")
        if not text.strip():
            self._error(400, "متن خالی است")
            return
        if len(text) > 500_000:
            self._error(413, "متن بزرگ است")
            return
        printer = str(payload.get("printer") or "")
        quality = str(payload.get("quality") or "normal")
        filename = str(payload.get("filename") or "متن.txt")
        try:
            job = ctx.jobs.submit(
                printer=printer,
                data=text.encode("utf-8"),
                filename=filename,
                doc_format="text/plain",
                quality=quality,
                source="web",
                job_name=filename,
            )
        except PrintError as exc:
            self._error(400, str(exc))
            return
        self._json(202, {"job_id": job.id, "status": job.status})
