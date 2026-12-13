"""تست رزولور mDNS/DNS-SD."""

import struct

import pytest

from printbridge.mdns import (
    CLASS_FLUSH,
    FLAG_QR,
    MdnsResponder,
    TYPE_A,
    TYPE_ANY,
    TYPE_PTR,
    TYPE_SRV,
    TYPE_TXT,
    decode_name,
    encode_name,
    parse_questions,
)


def make_query(name: str, qtype: int, qclass: int = 1, ident: int = 0) -> bytes:
    header = struct.pack(">HHHHHH", ident, 0, 1, 0, 0, 0)
    return header + encode_name(name) + struct.pack(">HH", qtype, qclass)


def iter_rrs(packet: bytes):
    """(name, type, class, ttl, rdata) برای همه‌ی رکوردهای answer/extra."""
    ident, flags, qd, an, ns, ar = struct.unpack(">HHHHHH", packet[:12])
    pos = 12
    for _ in range(qd):
        _, pos = decode_name(packet, pos)
        pos += 4
    for _ in range(an + ns + ar):
        name, pos = decode_name(packet, pos)
        rtype, cls, ttl, rdlen = struct.unpack(">HHIH", packet[pos : pos + 10])
        pos += 10
        rdata = packet[pos : pos + rdlen]
        pos += rdlen
        yield name, rtype, cls, ttl, rdata


@pytest.fixture()
def responder():
    return MdnsResponder(
        hostname="MyPC", ip="192.168.1.50", port=8630, instance="PrintBridge"
    )


class TestNameCodec:
    def test_encode_decode(self):
        raw = encode_name("_ipp._tcp.local")
        assert raw == b"\x04_ipp\x04_tcp\x05local\x00"
        name, pos = decode_name(raw, 0)
        assert name == "_ipp._tcp.local"
        assert pos == len(raw)

    def test_compression_pointer(self):
        # اشاره‌گر به offset 12 (نام test در آنجا قرار دارد)
        buf = b"xxxxxxxxxxxx" + b"\x04test\x00" + b"\xc0\x0c"
        name, pos = decode_name(buf, 18)
        assert name == "test"
        assert pos == 20


class TestResponses:
    def test_ptr_query(self, responder):
        q = make_query("_ipp._tcp.local", TYPE_PTR)
        resp = responder.build_response(q)
        assert resp is not None
        rrs = list(iter_rrs(resp))
        ptrs = [r for r in rrs if r[1] == TYPE_PTR]
        assert len(ptrs) == 1
        target, _ = decode_name(ptrs[0][4], 0)
        assert target == "PrintBridge._ipp._tcp.local"
        # رکوردهای تکمیلی: SRV, TXT, A
        types = {r[1] for r in rrs}
        assert TYPE_SRV in types and TYPE_TXT in types and TYPE_A in types
        # SRV باید پورت وب را اعلام کند
        srv = next(r for r in rrs if r[1] == TYPE_SRV)
        port = struct.unpack(">H", srv[4][4:6])[0]
        assert port == 8630

    def test_srv_query(self, responder):
        q = make_query("PrintBridge._ipp._tcp.local", TYPE_SRV)
        resp = responder.build_response(q)
        rrs = list(iter_rrs(resp))
        srv = [r for r in rrs if r[1] == TYPE_SRV]
        assert len(srv) == 1
        assert srv[0][2] & CLASS_FLUSH  # رکورد یکتا باید cache-flush داشته باشد

    def test_txt_query(self, responder):
        q = make_query("PrintBridge._ipp._tcp.local", TYPE_TXT)
        resp = responder.build_response(q)
        rrs = list(iter_rrs(resp))
        txt = next(r for r in rrs if r[1] == TYPE_TXT)
        # rdata = رشته‌های طول‌دار
        pos = 0
        kv = {}
        while pos < len(txt[4]):
            ln = txt[4][pos]
            item = txt[4][pos + 1 : pos + 1 + ln].decode()
            k, _, v = item.partition("=")
            kv[k] = v
            pos += 1 + ln
        assert kv["rp"] == "ipp/print"
        assert kv["txtvers"] == "1"
        assert "application/pdf" in kv["pdl"]

    def test_a_query(self, responder):
        q = make_query("myPC.local", TYPE_A)
        resp = responder.build_response(q)
        rrs = list(iter_rrs(resp))
        a = [r for r in rrs if r[1] == TYPE_A]
        assert len(a) == 1
        assert a[0][4] == bytes([192, 168, 1, 50])

    def test_any_query(self, responder):
        q = make_query("_ipp._tcp.local", TYPE_ANY)
        resp = responder.build_response(q)
        assert resp is not None

    def test_unrelated_query(self, responder):
        q = make_query("_http._tcp.local", TYPE_PTR)
        assert responder.build_response(q) is None

    def test_response_packet_ignored(self, responder):
        q = make_query("_ipp._tcp.local", TYPE_PTR)
        # شبیه‌سازی بسته‌ی پاسخ (QR=1)
        resp = bytearray(q)
        flags = struct.unpack(">H", q[2:4])[0] | FLAG_QR
        resp[2:4] = struct.pack(">H", flags)
        assert responder.build_response(bytes(resp)) is None

    def test_case_insensitive(self, responder):
        q = make_query("_IPP._TCP.LOCAL", TYPE_PTR)
        assert responder.build_response(q) is not None


class TestAnnouncement:
    def test_announcement_records(self, responder):
        pkt = responder.build_announcement()
        rrs = list(iter_rrs(pkt))
        types = {r[1] for r in rrs}
        assert types == {TYPE_PTR, TYPE_SRV, TYPE_TXT, TYPE_A}
        assert all(r[3] > 0 for r in rrs)

    def test_goodbye_zero_ttl(self, responder):
        pkt = responder.build_announcement("goodbye")
        rrs = list(iter_rrs(pkt))
        assert all(r[3] == 0 for r in rrs)
