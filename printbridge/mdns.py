"""پاسخ‌گوی mDNS/DNS-SD برای کشف خودکار پرینتر توسط اندروید (RFC 6762).

سرویس `_ipp._tcp.local.` را اعلام می‌کند تا «سرویس چاپ پیش‌فرض» اندروید
(مکریا) پرینتر مجازی پرینت‌بریج را خودکار پیدا کند.
"""

from __future__ import annotations

import socket
import struct
import threading
from typing import Optional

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


class MdnsResponder:
    """اعلام و پاسخ به کشف mDNS."""

    def __init__(
        self,
        hostname: str,
        ip: str,
        port: int,
        instance: str = "PrintBridge",
        txt: Optional[dict[str, str]] = None,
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

        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.available = False
        self.error = ""

    # ---------- نام‌های خودمان ----------

    def _matches(self, name: str, qtype: int) -> bool:
        n = norm(name)
        if n == self.service_type and qtype in (TYPE_PTR, TYPE_ANY):
            return True
        if n == norm(self.instance_fqdn) and qtype in (TYPE_SRV, TYPE_TXT, TYPE_ANY):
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
        answered_srv = False
        answered_txt = False
        answered_a = False
        for name, qtype, _qclass in matched:
            n = norm(name)
            if n == self.service_type and not answered_ptr:
                w2 = _Writer()
                w2.ptr(self.service_type, self.instance_fqdn)
                answers += w2.buf
                an += 1
                answered_ptr = True
            elif n == norm(self.instance_fqdn) and qtype in (TYPE_SRV, TYPE_ANY) and not answered_srv:
                w2 = _Writer()
                w2.srv(self.instance_fqdn, self.port, self.host_fqdn)
                answers += w2.buf
                an += 1
                answered_srv = True
            elif n == norm(self.instance_fqdn) and qtype in (TYPE_TXT, TYPE_ANY) and not answered_txt:
                w2 = _Writer()
                w2.txt(self.instance_fqdn, self.txt)
                answers += w2.buf
                an += 1
                answered_txt = True
            elif n == norm(self.host_fqdn) and qtype in (TYPE_A, TYPE_ANY) and not answered_a:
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
            w3.srv(self.instance_fqdn, self.port, self.host_fqdn)
            w3.txt(self.instance_fqdn, self.txt)
            w3.a(self.host_fqdn, self.ip)
            extra += w3.buf
            ar = 3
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

    def build_announcement(self, ttl_mode: str = "announce") -> bytes:
        """بسته‌ی اعلام (یا خداحافظی با TTL صفر)."""
        ttl = 0 if ttl_mode == "goodbye" else None
        w = _Writer()
        an = 0
        # PTR مشترک
        if ttl is None:
            w.ptr(self.service_type, self.instance_fqdn)
        else:
            w.rr(self.service_type, TYPE_PTR, 0, encode_name(self.instance_fqdn), flush=False)
        an += 1
        # SRV/TXT/A یکتا
        if ttl is None:
            w.srv(self.instance_fqdn, self.port, self.host_fqdn)
            w.txt(self.instance_fqdn, self.txt)
            w.a(self.host_fqdn, self.ip)
        else:
            w.rr(
                self.instance_fqdn,
                TYPE_SRV,
                0,
                struct.pack(">HHH", 0, 0, self.port) + encode_name(self.host_fqdn),
                flush=True,
            )
            parts = bytearray()
            for k, v in self.txt.items():
                item = f"{k}={v}".encode("utf-8")
                parts.append(len(item))
                parts += item
            w.rr(self.instance_fqdn, TYPE_TXT, 0, bytes(parts), flush=True)
            w.rr(self.host_fqdn, TYPE_A, 0, socket.inet_aton(self.ip), flush=True)
        an += 3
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

    def _handle_packet(self, data: bytes, addr: tuple[str, int]) -> None:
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
            return
        # پاسخ به QU → unicast، وگرنه multicast
        try:
            questions = parse_questions(data)
            qu = any((c & 0x8000) for _, _, c in questions)
        except DnsError:
            qu = False
        if qu:
            self._send(response, addr)
        else:
            self._send(response, (MDNS_GROUP, MDNS_PORT))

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
            mreq = struct.pack("4sl", socket.inet_aton(MDNS_GROUP), socket.INADDR_ANY)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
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

        # اعلام اولیه (۲ بسته)
        announcement = self.build_announcement()
        self._send(announcement, (MDNS_GROUP, MDNS_PORT))
        threading.Timer(1.0, lambda: self._send(announcement, (MDNS_GROUP, MDNS_PORT))).start()
        return True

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
        # خداحافظی (TTL صفر) تا کلاینت‌ها فوری حذف کنند
        if self._sock is not None:
            try:
                self._send(self.build_announcement("goodbye"), (MDNS_GROUP, MDNS_PORT))
            except Exception:
                pass
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                mreq = struct.pack("4sl", socket.inet_aton(MDNS_GROUP), socket.INADDR_ANY)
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
