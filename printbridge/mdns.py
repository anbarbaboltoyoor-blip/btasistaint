"""پاسخ‌گوی mDNS/DNS-SD برای کشف خودکار پرینتر توسط اندروید (RFC 6762).

سرویس `_ipp._tcp.local.` را اعلام می‌کند تا «سرویس چاپ پیش‌فرض» اندروید
(مکریا) پرینتر مجازی پرینت‌بریج را خودکار پیدا کند.
"""

from __future__ import annotations

import socket
import struct
import threading
from typing import Callable, Optional

MDNS_GROUP = "224.0.0.251"
MDNS_PORT = 5353

TYPE_A = 1
TYPE_PTR = 12
TYPE_TXT = 16
TYPE_AAAA = 28
TYPE_SRV = 33
TYPE_ANY = 255
CLASS_IN = 1
CLASS_FLUSH = 0x8000  # bit پاک‌سازی کش برای رکوردهای یکتا

TTL_SHARED = 4500
TTL_HOST = 120

# IP TTL بسته‌های mDNS (RFC 6762): گیرنده‌های سخت‌گیر (مثل اندروید) بسته‌هایی
# با TTL غیر از 255 را بی‌صدا رد می‌کنند — باید 255 بفرستیم.
MCAST_TTL = 255
UNICAST_TTL = 255
# اعلام دوره‌ای تا گیرنده‌هایی که بسته‌ی اول را از دست داده‌اند هم پیدا کنند
# کاوش اندروید با پرسش/گوش‌دادن انجام می‌شود؛ اعلام دوره‌ای برای
# گیرنده‌های جاافتاده — ۱۵ ثانیه تا منتظرماندن حداکثری ۶۰ثانیه‌ای کم شود
ANNOUNCE_INTERVAL = 15.0

FLAG_QR = 0x8000
FLAG_AA = 0x0400
FLAG_OPCODE = 0x7800


class DnsError(Exception):
    pass


# ---------- نام‌های DNS ----------

def encode_name(name: str) -> bytes:
    out = bytearray()
    for label in name.strip(".").split("."):
        if not label:
            continue
        b = label.encode("utf-8")
        out.append(len(b))
        out += b
    out.append(0)
    return bytes(out)


def decode_name(buf: bytes, pos: int) -> tuple[str, int]:
    """کدگشایی نام (با پشتیبانی از اشاره‌گر فشرده‌سازی). خروجی: (نام، موقعیت بعد)."""
    labels: list[str] = []
    jumped = False
    end = pos
    seen: set[int] = set()
    while True:
        if pos >= len(buf):
            raise DnsError("نام ناقص")
        length = buf[pos]
        if length == 0:
            pos += 1
            if not jumped:
                end = pos
            break
        if length & 0xC0 == 0xC0:
            if pos + 1 >= len(buf):
                raise DnsError("اشاره‌گر ناقص")
            ptr = ((length & 0x3F) << 8) | buf[pos + 1]
            if not jumped:
                end = pos + 2
            jumped = True
            if ptr in seen:
                raise DnsError("حلقه‌ی اشاره‌گر")
            seen.add(ptr)
            pos = ptr
            continue
        if length & 0xC0:
            raise DnsError("طول برچسب نامعتبر")
        pos += 1
        if pos + length > len(buf):
            raise DnsError("برچسب ناقص")
        labels.append(buf[pos : pos + length].decode("utf-8", "replace"))
        pos += length
        if not jumped:
            end = pos
    return ".".join(labels), end


def norm(name: str) -> str:
    return name.strip(".").lower()


# ---------- پیام‌ها ----------

def parse_header(buf: bytes) -> tuple[int, int, int, int, int, int, int]:
    if len(buf) < 12:
        raise DnsError("هدر ناقص")
    ident, flags, qd, an, ns, ar = struct.unpack(">HHHHHH", buf[:12])
    return ident, flags, qd, an, ns, ar


def parse_questions(buf: bytes) -> list[tuple[str, int, int]]:
    _, _, qd, _, _, _ = parse_header(buf)
    pos = 12
    questions = []
    for _ in range(qd):
        name, pos = decode_name(buf, pos)
        if pos + 4 > len(buf):
            raise DnsError("سوال ناقص")
        qtype, qclass = struct.unpack(">HH", buf[pos : pos + 4])
        pos += 4
        questions.append((name, qtype, qclass))
    return questions


class _Writer:
    def __init__(self) -> None:
        self.buf = bytearray()

    def name(self, n: str) -> None:
        self.buf += encode_name(n)

    def rr(self, name: str, rtype: int, ttl: int, rdata: bytes, flush: bool = False) -> None:
        self.name(name)
        cls = CLASS_IN | (CLASS_FLUSH if flush else 0)
        self.buf += struct.pack(">HHIH", rtype, cls, ttl, len(rdata))
        self.buf += rdata

    def ptr(self, name: str, target: str, ttl: int = TTL_SHARED) -> None:
        self.rr(name, TYPE_PTR, ttl, encode_name(target), flush=False)

    def srv(self, name: str, port: int, target: str, ttl: int = TTL_SHARED) -> None:
        rdata = struct.pack(">HHH", 0, 0, port) + encode_name(target)
        self.rr(name, TYPE_SRV, ttl, rdata, flush=True)

    def txt(self, name: str, kv: dict[str, str], ttl: int = TTL_SHARED) -> None:
        parts = bytearray()
        for k, v in kv.items():
            item = f"{k}={v}".encode("utf-8")
            parts.append(len(item))
            parts += item
        self.rr(name, TYPE_TXT, ttl, bytes(parts), flush=True)

    def a(self, name: str, ip: str, ttl: int = TTL_HOST) -> None:
        self.rr(name, TYPE_A, ttl, socket.inet_aton(ip), flush=True)


def _header(ident: int, flags: int, qd: int, an: int, ns: int = 0, ar: int = 0) -> bytes:
    return struct.pack(">HHHHHH", ident, flags, qd, an, ns, ar)


def _local_ipv4s() -> list[str]:
    """آدرس‌های IPv4 کارت‌های شبکه (بدون حلقه‌ای) برای عضویت/ارسال چندکارتی."""
    ips: list[str] = []

    def add(ip: str) -> None:
        if ip and not ip.startswith("127.") and ip not in ips:
            ips.append(ip)

    # آدرس خروجی به سمت گروه multicast (مرتبط‌ترین کارت)
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((MDNS_GROUP, MDNS_PORT))
            add(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        pass
    # آدرس مسیر پیش‌فرض
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("1.1.1.1", 53))
            add(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        pass
    # همه‌ی کارت‌ها از روی نام میزبان
    for name in (socket.gethostname(), socket.getfqdn()):
        try:
            for info in socket.getaddrinfo(
                name, None, socket.AF_INET, socket.SOCK_DGRAM
            ):
                add(info[4][0])
        except OSError:
            continue
    return ips


class MdnsResponder:
    """اعلام و پاسخ به کشف mDNS."""

    def __init__(
        self,
        hostname: str,
        ip: str,
        port: int,
        instance: str = "PrintBridge",
        txt: Optional[dict[str, str]] = None,
        services_provider: Optional[Callable[[], list[dict]]] = None,
    ):
        self.hostname = norm(hostname) or "printbridge-host"
        self.ip = ip
        self.port = port
        self.instance = instance
        self.txt = {
            "txtvers": "1",
            "rp": "ipp/print",
            "ty": "PrintBridge",
            "pdl": "application/pdf,image/jpeg,image/png,text/plain",
            "note": "PrintBridge shared printer",
        }
        if txt:
            self.txt.update(txt)

        self.service_type = "_ipp._tcp.local"
        self.instance_fqdn = f"{self.instance}.{self.service_type}"
        self.host_fqdn = f"{self.hostname}.local"

        # هر پرینتر ویندوز یک سرویس mDNS جداگانه در لیست چاپ اندروید
        self.services_provider = services_provider
        self._initial_service = {
            "instance": self.instance,
            "name": self.instance,
            "rp": self.txt.get("rp", "ipp/print"),
            "note": self.txt.get("note", self.instance),
        }
        self._services: list[dict] = [dict(self._initial_service)]
        self._instance_map: dict[str, dict] = {}
        self._reindex()

        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.available = False
        self.error = ""
        self._mcast_ips: list[str] = []
        self._announce_timer: Optional[threading.Timer] = None
        self.queries_seen = 0
        self.responses_sent = 0
        self.announcements_sent = 0

    def status(self) -> dict:
        """وضعیت برای نمایش در رابط کاربری."""
        return {
            "available": self.available,
            "error": self.error,
            "port": MDNS_PORT,
            "ip": self.ip,
            "service": f"{self.instance}.{self.service_type}",
            "queries_seen": self.queries_seen,
            "responses_sent": self.responses_sent,
            "announcements_sent": self.announcements_sent,
        }

    # ---------- سرویس‌ها (هر پرینتر جداگانه) ----------

    @staticmethod
    def _truncate_label(name: str) -> str:
        """نام سرویس باید ≤63 بایت باشد (محدودیت برچسب DNS)."""
        raw = name.encode("utf-8")
        if len(raw) <= 63:
            return name
        return raw[:63].decode("utf-8", "ignore") or "printer"

    def _svc_fqdn(self, svc: dict) -> str:
        return f"{svc['instance']}.{self.service_type}"

    @staticmethod
    def _fit_txt(key: str, value: str) -> str:
        """هر رشته‌ی TXT حداکثر ۲۵۵ بایت (محدودیت DNS)."""
        key_b = key.encode("utf-8")
        raw = key_b + b"=" + value.encode("utf-8")
        if len(raw) <= 255:
            return value
        budget = 255 - len(key_b) - 1
        if budget <= 0:
            return ""
        return raw[len(key_b) + 1 :][:budget].decode("utf-8", "ignore")

    def _service_txt(self, svc: dict) -> dict[str, str]:
        kv = dict(self.txt)
        kv["rp"] = self._fit_txt("rp", svc.get("rp") or "ipp/print")
        kv["note"] = self._fit_txt(
            "note", svc.get("note") or svc.get("name") or self.instance
        )
        return kv

    def _reindex(self) -> None:
        self._instance_map = {
            norm(self._svc_fqdn(svc)): svc for svc in self._services
        }

    def _normalize_services(self, services: list[dict]) -> list[dict]:
        out: list[dict] = []
        seen: set[str] = set()
        for s in services or []:
            if not isinstance(s, dict):
                continue
            name = str(s.get("name") or "").strip()
            if not name:
                continue
            rp = str(s.get("rp") or "ipp/print")
            if len(f"rp={rp}".encode("utf-8")) > 255:
                continue  # خارج از محدودیت ۲۵۵ بایتی TXT — قابل استفاده نیست
            inst = self._truncate_label(name)
            counter = 2
            while inst in seen:
                inst = self._truncate_label(f"{name} ({counter})")
                counter += 1
            seen.add(inst)
            out.append(
                {
                    "instance": inst,
                    "name": name,
                    "rp": rp,
                    "note": str(s.get("note") or name),
                }
            )
        return out

    def set_services(self, services: list[dict], *, announce: bool = True) -> None:
        """به‌روزرسانی فهرست سرویس‌ها؛ برای مدخل‌های حذف‌شده خداحافظی می‌فرستد."""
        normalized = self._normalize_services(services)
        if not normalized or normalized == self._services:
            return
        old = self._services
        old_instances = {s["instance"] for s in old}
        new_instances = {s["instance"] for s in normalized}
        removed = [s for s in old if s["instance"] not in new_instances]
        added = [s for s in normalized if s["instance"] not in old_instances]
        self._services = normalized
        self._reindex()
        if not announce or self._sock is None:
            return
        for svc in removed:
            self._send_multicast(
                self.build_announcement("goodbye", services=[svc], include_host=False)
            )
        if added:
            self._send_multicast(self.build_announcement(services=added))

    # ---------- نام‌های خودمان ----------

    def _matches(self, name: str, qtype: int) -> bool:
        n = norm(name)
        if n == self.service_type and qtype in (TYPE_PTR, TYPE_ANY):
            return True
        if n in self._instance_map and qtype in (TYPE_SRV, TYPE_TXT, TYPE_ANY):
            return True
        if n == norm(self.host_fqdn) and qtype in (TYPE_A, TYPE_ANY):
            return True
        return False

    # ---------- ساخت پاسخ ----------

    def build_response(self, query: bytes) -> Optional[bytes]:
        """اگر query مربوط به ما باشد، بایت‌های پاسخ را می‌سازد."""
        try:
            ident, flags, qd, _, _, _ = parse_header(query)
            if flags & FLAG_QR or flags & FLAG_OPCODE:
                return None  # پاسخ است یا opcode غیرمعمول
            if qd == 0:
                return None
            questions = parse_questions(query)
        except DnsError:
            return None

        matched = [(n, t, c) for (n, t, c) in questions if self._matches(n, t)]
        if not matched:
            return None

        # حالت legacy (پورت مبدأ ≠ 5353): شناسه‌ی پیام را کپی می‌کنیم
        legacy = False
        # (در build_response صرفاً پاسخ می‌سازیم؛ ارسال در لایه‌ی شبکه)

        w = _Writer()
        answers = bytearray()
        an = 0
        extra = bytearray()
        ar = 0

        # پاسخ: هر سوالِ منطبق را جواب می‌دهیم
        answered_ptr = False
        answered_srv: set[str] = set()
        answered_txt: set[str] = set()
        answered_a = False
        for name, qtype, _qclass in matched:
            n = norm(name)
            if (
                n == self.service_type
                and qtype in (TYPE_PTR, TYPE_ANY)
                and not answered_ptr
            ):
                w2 = _Writer()
                for svc in self._services:
                    w2.ptr(self.service_type, self._svc_fqdn(svc))
                answers += w2.buf
                an += len(self._services)
                answered_ptr = True
            if n in self._instance_map and qtype in (TYPE_SRV, TYPE_ANY):
                svc = self._instance_map[n]
                if svc["instance"] not in answered_srv:
                    w2 = _Writer()
                    w2.srv(self._svc_fqdn(svc), self.port, self.host_fqdn)
                    answers += w2.buf
                    an += 1
                    answered_srv.add(svc["instance"])
            if n in self._instance_map and qtype in (TYPE_TXT, TYPE_ANY):
                svc = self._instance_map[n]
                if svc["instance"] not in answered_txt:
                    w2 = _Writer()
                    w2.txt(self._svc_fqdn(svc), self._service_txt(svc))
                    answers += w2.buf
                    an += 1
                    answered_txt.add(svc["instance"])
            if (
                n == self.host_fqdn
                and qtype in (TYPE_A, TYPE_ANY)
                and not answered_a
            ):
                w2 = _Writer()
                w2.a(self.host_fqdn, self.ip)
                answers += w2.buf
                an += 1
                answered_a = True

        if an == 0:
            return None

        # رکوردهای تکمیلی
        if answered_ptr:
            w3 = _Writer()
            for svc in self._services:
                if svc["instance"] not in answered_srv:
                    w3.srv(self._svc_fqdn(svc), self.port, self.host_fqdn)
                    ar += 1
                if svc["instance"] not in answered_txt:
                    w3.txt(self._svc_fqdn(svc), self._service_txt(svc))
                    ar += 1
            if not answered_a:
                w3.a(self.host_fqdn, self.ip)
                ar += 1
            extra += w3.buf
        elif answered_srv and not answered_a:
            w3 = _Writer()
            w3.a(self.host_fqdn, self.ip)
            extra += w3.buf
            ar = 1

        # بخش سوال کپی می‌شود (نام + نوع + کلاس)
        qsection = bytearray()
        pos = 12
        for _ in range(qd):
            start = pos
            _, pos = decode_name(query, pos)
            qsection += query[start:pos]
            qsection += query[pos : pos + 4]
            pos += 4

        header = _header(0, FLAG_QR | FLAG_AA, qd, an, 0, ar)
        return bytes(header) + bytes(qsection) + bytes(answers) + bytes(extra)

    def build_announcement(
        self,
        ttl_mode: str = "announce",
        services: Optional[list[dict]] = None,
        include_host: bool = True,
    ) -> bytes:
        """بسته‌ی اعلام (یا خداحافظی با TTL صفر) برای سرویس‌های داده‌شده یا همه."""
        goodbye = ttl_mode == "goodbye"
        chosen = self._services if services is None else services
        w = _Writer()
        an = 0
        for svc in chosen:
            fqdn = self._svc_fqdn(svc)
            # PTR مشترک
            if goodbye:
                w.rr(self.service_type, TYPE_PTR, 0, encode_name(fqdn), flush=False)
            else:
                w.ptr(self.service_type, fqdn)
            an += 1
            # SRV
            srv_rdata = struct.pack(">HHH", 0, 0, self.port) + encode_name(
                self.host_fqdn
            )
            w.rr(fqdn, TYPE_SRV, 0 if goodbye else TTL_SHARED, srv_rdata, flush=True)
            an += 1
            # TXT
            parts = bytearray()
            for k, v in self._service_txt(svc).items():
                item = f"{k}={v}".encode("utf-8")
                parts.append(len(item))
                parts += item
            w.rr(
                fqdn,
                TYPE_TXT,
                0 if goodbye else TTL_SHARED,
                bytes(parts),
                flush=True,
            )
            an += 1
        # رکورد A میزبان (فقط در اعلام؛ در خداحافظیِ تک‌سرویسی حذف نمی‌شود)
        if include_host:
            if goodbye:
                w.rr(self.host_fqdn, TYPE_A, 0, socket.inet_aton(self.ip), flush=True)
            else:
                w.a(self.host_fqdn, self.ip)
            an += 1
        header = _header(0, FLAG_QR | FLAG_AA, 0, an, 0, 0)
        return header + bytes(w.buf)

    # ---------- ارسال/دریافت شبکه ----------

    def _send(self, data: bytes, addr: tuple[str, int]) -> None:
        if self._sock is None:
            return
        try:
            self._sock.sendto(data, addr)
        except OSError:
            pass

    def _send_multicast(self, data: bytes) -> None:
        """ارسال multicast روی همه‌ی کارت‌های شبکه (هر کارت با آدرس خودش)."""
        sock = self._sock
        if sock is None:
            return
        for ip in self._mcast_ips or [None]:
            try:
                if ip:
                    sock.setsockopt(
                        socket.IPPROTO_IP,
                        socket.IP_MULTICAST_IF,
                        socket.inet_aton(ip),
                    )
                sock.sendto(data, (MDNS_GROUP, MDNS_PORT))
            except OSError:
                continue

    def _handle_packet(self, data: bytes, addr: tuple[str, int]) -> None:
        # شمارش پرس‌وجوهای دریافتی (برای دیاگنویز در رابط کاربری)
        try:
            _ident, flags, qd, _an, _ns, _ar = parse_header(data)
            if not (flags & FLAG_QR) and qd > 0:
                self.queries_seen += 1
        except DnsError:
            pass
        legacy = addr[1] != MDNS_PORT
        response = self.build_response(data)
        if response is None:
            return
        if legacy:
            # legacy unicast: شناسه‌ی پیام کپی و بدون bit پاک‌سازی کش
            try:
                ident = struct.unpack(">H", data[:2])[0]
                response = bytearray(response)
                response[0:2] = struct.pack(">H", ident)
                response = _strip_flush_bits(bytes(response))
            except (struct.error, IndexError):
                pass
            self._send(response, addr)
            self.responses_sent += 1
            return
        # پاسخ به QU → unicast، وگرنه multicast روی همه‌ی کارت‌ها
        try:
            questions = parse_questions(data)
            qu = any((c & 0x8000) for _, _, c in questions)
        except DnsError:
            qu = False
        if qu:
            self._send(response, addr)
        else:
            self._send_multicast(response)
        self.responses_sent += 1

    def start(self) -> bool:
        if self._thread and self._thread.is_alive():
            return self.available
        self._stop.clear()
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.bind(("", MDNS_PORT))
            # TTL مطابق RFC 6762 — گیرنده‌های سخت‌گیر (اندروید) بسته‌ی دیگر را رد می‌کنند
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, MCAST_TTL)
            except OSError:
                pass
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, UNICAST_TTL)
            except OSError:
                pass
            # عضویت در گروه روی همه‌ی کارت‌ها + پشتیبان INADDR_ANY
            self._mcast_ips = _local_ipv4s()
            for ip in self._mcast_ips:
                try:
                    mreq = struct.pack(
                        "4s4s", socket.inet_aton(MDNS_GROUP), socket.inet_aton(ip)
                    )
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
                except OSError:
                    continue
            try:
                mreq = struct.pack(
                    "4s4s",
                    socket.inet_aton(MDNS_GROUP),
                    socket.inet_aton("0.0.0.0"),
                )
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            except OSError:
                pass
            sock.setblocking(False)
            self._sock = sock
            self.available = True
            self.error = ""
        except OSError as exc:
            self.available = False
            self.error = str(exc)
            self._sock = None
            return False

        self._thread = threading.Thread(target=self._loop, name="mdns", daemon=True)
        self._thread.start()

        # سرویس‌ها از فهرست فعلی پرینترها + خداحافظی با مدخل قدیمی (تک‌پرینتر)
        if self.services_provider is not None:
            try:
                self.set_services(self.services_provider(), announce=False)
                current = {s["instance"] for s in self._services}
                if self._initial_service["instance"] not in current:
                    self._send_multicast(
                        self.build_announcement(
                            "goodbye",
                            services=[self._initial_service],
                            include_host=False,
                        )
                    )
            except Exception:
                pass

        # اعلام اولیه (۲ بسته) + اعلام دوره‌ای برای گیرنده‌های جاافتاده
        self._send_multicast(self.build_announcement())
        self.announcements_sent += 1
        self._schedule_announce(1.0)
        return True

    def _schedule_announce(self, delay: float) -> None:
        if self._stop.is_set():
            return
        timer = threading.Timer(delay, self._announce_tick)
        timer.daemon = True
        self._announce_timer = timer
        timer.start()

    def _announce_tick(self) -> None:
        if self._stop.is_set() or self._sock is None:
            return
        # به‌روزرسانی فهرست پرینترها (اضافه/حذف‌شده‌ها اعلام می‌شوند)
        if self.services_provider is not None:
            try:
                self.set_services(self.services_provider())
            except Exception:
                pass
        try:
            self._send_multicast(self.build_announcement())
            self.announcements_sent += 1
        except Exception:
            pass
        self._schedule_announce(ANNOUNCE_INTERVAL)

    def _loop(self) -> None:
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                return
            try:
                data, addr = sock.recvfrom(9000)
            except (BlockingIOError, OSError):
                self._stop.wait(0.2)
                continue
            self._handle_packet(data, (addr[0], addr[1]))

    def stop(self) -> None:
        self._stop.set()
        if self._announce_timer is not None:
            try:
                self._announce_timer.cancel()
            except Exception:
                pass
            self._announce_timer = None
        # خداحافظی (TTL صفر) تا کلاینت‌ها فوری حذف کنند
        if self._sock is not None:
            try:
                self._send_multicast(self.build_announcement("goodbye"))
            except Exception:
                pass
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                mreq = struct.pack(
                    "4s4s",
                    socket.inet_aton(MDNS_GROUP),
                    socket.inet_aton("0.0.0.0"),
                )
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_DROP_MEMBERSHIP, mreq)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
        self.available = False


def _strip_flush_bits(packet: bytes) -> bytes:
    """در پاسخ‌های legacy نباید bit پاک‌سازی کش (0x8000) در کلاس رکوردها باشد."""
    try:
        _, _, qd, an, ns, ar = parse_header(packet)
    except DnsError:
        return packet
    buf = bytearray(packet)
    pos = 12
    try:
        for _ in range(qd):
            _, pos = decode_name(bytes(buf), pos)
            pos += 4
        for _ in range(an + ns + ar):
            _, pos = decode_name(bytes(buf), pos)
            if pos + 10 > len(buf):
                return bytes(buf)
            cls = struct.unpack(">H", buf[pos + 2 : pos + 4])[0]
            if cls & CLASS_FLUSH:
                struct.pack_into(">H", buf, pos + 2, cls & ~CLASS_FLUSH)
            rdlen = struct.unpack(">H", buf[pos + 8 : pos + 10])[0]
            pos += 10 + rdlen
    except (DnsError, struct.error):
        return bytes(buf)
    return bytes(buf)
