"""هماهنگ‌کننده‌ی اصلی: پرینتر، صف چاپ، سرور وب، mDNS و رابط کاربری."""

from __future__ import annotations

import socket
import sys
import time
from typing import Optional

from . import APP_NAME, __version__
from .config import Config
from .ipp.ops import IppHandler, INSTANCE_NAME
from .jobs import JobManager
from .mdns import MdnsResponder
from .platform_base import PrinterBackend
from .web.httpd import HttpServer, ServerContext


_ips_cache: list[str] = []
_ips_cache_at = 0.0


def detect_ips(ttl: float = 10.0) -> list[str]:
    """آدرس‌های IPv4 این ماشین (با کش چندثانیه‌ای)."""
    global _ips_cache, _ips_cache_at
    import time as _time

    if _ips_cache and (_time.time() - _ips_cache_at) < ttl:
        return list(_ips_cache)
    _ips_cache = _detect_ips_now()
    _ips_cache_at = _time.time()
    return list(_ips_cache)


def _detect_ips_now() -> list[str]:
    """آدرس‌های IPv4 این ماشین (مرتب‌شده؛ اول آدرسِ مسیرِ فعال)."""
    ips: list[str] = []

    def add(ip: str) -> None:
        if ip and ip not in ips and not ip.startswith("127."):
            ips.append(ip)

    # آدرسِ انتخاب‌شده برای خروج (بدون ارسال بسته)
    for target in ("1.1.1.1", "8.8.8.8", "208.67.222.222"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect((target, 53))
                add(s.getsockname()[0])
            finally:
                s.close()
            if ips:
                break
        except OSError:
            continue

    # همه‌ی کارت‌های شبکه
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(info[4][0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.getfqdn(), None, socket.AF_INET):
            add(info[4][0])
    except OSError:
        pass

    ips.sort()
    if ips:  # آدرس فعال را اول نگه دار
        primary = None
        for target in ("1.1.1.1",):
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    s.connect((target, 53))
                    primary = s.getsockname()[0]
                finally:
                    s.close()
            except OSError:
                pass
        if primary in ips:
            ips.remove(primary)
            ips.insert(0, primary)
    ips.append("127.0.0.1")
    return ips


def hostname() -> str:
    try:
        name = socket.gethostname()
        return name.split(".")[0] or "printbridge"
    except Exception:
        return "printbridge"


def create_backend(config: Config) -> PrinterBackend:
    if sys.platform == "win32":
        from .platform_win import WindowsBackend

        return WindowsBackend()
    from .platform_stub import StubBackend

    return StubBackend(config.output_dir or None)


class Application:
    """کل برنامه (بدون وابستگی به GUI)."""

    def __init__(
        self,
        config: Optional[Config] = None,
        backend: Optional[PrinterBackend] = None,
    ):
        self.config = config or Config.load()
        self.backend = backend or create_backend(self.config)
        self.jobs = JobManager(
            self.backend, max_upload_bytes=self.config.max_upload_mb * 1024 * 1024
        )
        self.ipp = IppHandler(self.jobs, self.backend, self.host_tuple)
        self.http = HttpServer(self._make_ctx(), self.config.web_port)
        self.mdns: Optional[MdnsResponder] = None
        self.started_at = time.time()
        self.last_error = ""

    # ---------- اطلاعات میزبان ----------

    def host_tuple(self) -> tuple[str, str, int]:
        port = self.http.port if self.http and self.http.running else self.config.web_port
        ips = detect_ips()
        primary = ips[0] if ips else "127.0.0.1"
        return hostname(), primary, port

    def urls(self) -> list[str]:
        port = self.http.port if self.http and self.http.running else self.config.web_port
        return [f"http://{ip}:{port}/" for ip in detect_ips()]

    def ipp_uri(self) -> str:
        _h, ip, port = self.host_tuple()
        return f"ipp://{ip}:{port}/ipp/print"

    def _make_ctx(self) -> ServerContext:
        return ServerContext(
            jobs=self.jobs,
            backend=self.backend,
            ipp_handler=self.ipp,
            host_provider=self.host_tuple,
            urls_provider=self.urls,
            mdns_provider=self.mdns_status,
        )

    def mdns_status(self) -> dict:
        if not self.config.mdns_enabled:
            return {"enabled": False, "available": False}
        if self.mdns is None:
            return {"enabled": True, "available": False, "error": "راه‌اندازی نشده"}
        status = {"enabled": True}
        status.update(self.mdns.status())
        return status

    def _mdns_services(self) -> list[dict]:
        """هر پرینتر آماده = یک سرویس mDNS جداگانه در لیست چاپ اندروید.

        نام سرویس، TXT note و مسیر rp همگی به پرینتر ویندوز اشاره می‌کنند؛
        اگر هیچ پرینتری آماده نباشد، یک مدخل «چتری» برای پرینتر پیش‌فرض می‌ماند.
        """
        from urllib.parse import quote

        try:
            printers = [p for p in self.backend.list_printers() if p.ok]
        except Exception:
            printers = []
        services = [
            {
                "name": p.name,
                "rp": "printers/" + quote(p.name, safe=""),
                "note": p.name,
            }
            for p in printers
        ]
        if not services:
            services = [
                {
                    "name": INSTANCE_NAME,
                    "rp": "ipp/print",
                    "note": "PrintBridge shared printer",
                }
            ]
        return services

    # ---------- شروع/توقف ----------

    @property
    def running(self) -> bool:
        return bool(self.http and self.http.running)

    def start(self) -> bool:
        """سرور وب + صف چاپ + mDNS را شروع می‌کند."""
        if self.running:
            return True
        self.last_error = ""
        self.jobs.start()

        if not self.http.start():
            self.last_error = (
                f"پورت {self.config.web_port} در دسترس نیست: {self.http.error}"
            )
            self.jobs.stop()
            return False

        # mDNS (اختیاری — شکست آن برنامه را متوقف نمی‌کند)
        if self.config.mdns_enabled:
            _h, ip, _p = self.host_tuple()
            self.mdns = MdnsResponder(
                hostname=hostname(), ip=ip, port=self.http.port,
                instance=INSTANCE_NAME,
                txt={"rp": "ipp/print"},
                services_provider=self._mdns_services,
            )
            self.mdns.start()
        return True

    def stop(self) -> None:
        if self.mdns is not None:
            try:
                self.mdns.stop()
            except Exception:
                pass
            self.mdns = None
        if self.http is not None:
            self.http.stop()
        try:
            self.jobs.stop()
        except Exception:
            pass

    def restart(self) -> bool:
        self.stop()
        # پورت ممکن است عوض شده باشد
        self.http = HttpServer(self._make_ctx(), self.config.web_port)
        return self.start()

    # ---------- متفرقه ----------

    def open_web(self) -> None:
        import webbrowser

        urls = self.urls()
        target = urls[0] if urls else f"http://127.0.0.1:{self.config.web_port}/"
        webbrowser.open(target)

    def info_lines(self) -> list[str]:
        lines = [
            f"{APP_NAME} v{__version__}",
            *[f"URL: {u}" for u in self.urls()],
            f"IPP: {self.ipp_uri()}",
        ]
        st = self.mdns_status()
        if not st.get("enabled"):
            lines.append("mDNS: غیرفعال")
        elif st.get("available"):
            lines.append("mDNS: فعال — کشف خودکار پرینتر (پورت 5353)")
        else:
            lines.append(f"mDNS: در دسترس نیست — {st.get('error') or 'نامشخص'}")
        return lines
