"""تست سرویس‌های چندگانه mDNS (هر پرینتر ویندوز یک ورودی در لیست اندروید)."""

import struct

from printbridge.mdns import (
    MdnsResponder,
    TYPE_A,
    TYPE_PTR,
    TYPE_SRV,
    TYPE_TXT,
    decode_name,
    encode_name,
)


def make_query(name: str, qtype: int, qclass: int = 1, ident: int = 0) -> bytes:
    header = struct.pack(">HHHHHH", ident, 0, 1, 0, 0, 0)
    return header + encode_name(name) + struct.pack(">HH", qtype, qclass)


def iter_rrs(packet: bytes):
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


def parse_txt(rdata: bytes) -> dict:
    pos = 0
    kv = {}
    while pos < len(rdata):
        ln = rdata[pos]
        item = rdata[pos + 1 : pos + 1 + ln].decode()
        k, _, v = item.partition("=")
        kv[k] = v
        pos += 1 + ln
    return kv


def two_services() -> MdnsResponder:
    r = MdnsResponder(hostname="MyPC", ip="192.168.1.50", port=8630)
    r.set_services(
        [
            {"name": "HP LaserJet", "rp": "printers/HP%20LaserJet"},
            {"name": "Canon G3010", "rp": "printers/Canon%20G3010"},
        ],
        announce=False,
    )
    return r


def test_ptr_lists_all_printers():
    r = two_services()
    resp = r.build_response(make_query("_ipp._tcp.local", TYPE_PTR))
    assert resp is not None
    rrs = list(iter_rrs(resp))
    ptrs = [x for x in rrs if x[1] == TYPE_PTR]
    assert len(ptrs) == 2
    targets = {decode_name(p[4], 0)[0] for p in ptrs}
    assert targets == {
        "HP LaserJet._ipp._tcp.local",
        "Canon G3010._ipp._tcp.local",
    }
    # رکوردهای تکمیلی: SRV و TXT برای هر دو + A مشترک
    assert len([x for x in rrs if x[1] == TYPE_SRV]) == 2
    assert len([x for x in rrs if x[1] == TYPE_TXT]) == 2
    assert len([x for x in rrs if x[1] == TYPE_A]) == 1


def test_srv_for_specific_printer():
    r = two_services()
    resp = r.build_response(make_query("Canon G3010._ipp._tcp.local", TYPE_SRV))
    rrs = list(iter_rrs(resp))
    srvs = [x for x in rrs if x[1] == TYPE_SRV]
    assert len(srvs) == 1
    target, _ = decode_name(srvs[0][4][6:], 0)
    assert target == "mypc.local"


def test_txt_has_encoded_rp_and_note():
    r = two_services()
    resp = r.build_response(make_query("HP LaserJet._ipp._tcp.local", TYPE_TXT))
    rrs = list(iter_rrs(resp))
    txt = next(x for x in rrs if x[1] == TYPE_TXT)
    kv = parse_txt(txt[4])
    assert kv["rp"] == "printers/HP%20LaserJet"
    assert kv["note"] == "HP LaserJet"


def test_announcement_contains_all_services():
    r = two_services()
    rrs = list(iter_rrs(r.build_announcement()))
    assert len([x for x in rrs if x[1] == TYPE_PTR]) == 2
    assert len([x for x in rrs if x[1] == TYPE_SRV]) == 2
    assert len([x for x in rrs if x[1] == TYPE_TXT]) == 2
    assert len([x for x in rrs if x[1] == TYPE_A]) == 1
    assert all(x[3] > 0 for x in rrs)


def test_goodbye_only_selected_service_without_host():
    r = two_services()
    svc = next(s for s in r._services if s["instance"] == "HP LaserJet")
    pkt = r.build_announcement("goodbye", services=[svc], include_host=False)
    rrs = list(iter_rrs(pkt))
    assert len(rrs) == 3  # PTR + SRV + TXT
    assert all(x[3] == 0 for x in rrs)
    assert not any(x[1] == TYPE_A for x in rrs)


def test_set_services_replaces_list():
    r = two_services()
    r.set_services(
        [{"name": "Epson L3110", "rp": "printers/Epson%20L3110"}], announce=False
    )
    resp = r.build_response(make_query("_ipp._tcp.local", TYPE_PTR))
    rrs = list(iter_rrs(resp))
    ptrs = [x for x in rrs if x[1] == TYPE_PTR]
    assert len(ptrs) == 1
    assert decode_name(ptrs[0][4], 0)[0] == "Epson L3110._ipp._tcp.local"


def test_long_persian_name_truncated_to_label_limit():
    r = MdnsResponder(hostname="MyPC", ip="192.168.1.50", port=8630)
    long_name = "پرینتر جوهرافشان خیلی بزرگ برای تست محدودیت برچسب دی‌ان‌اس " * 3
    r.set_services([{"name": long_name, "rp": "printers/x"}], announce=False)
    inst = r._services[0]["instance"]
    assert len(inst.encode("utf-8")) <= 63
    # باید بتوان در پاسخ PTR هم استفاده کرد
    resp = r.build_response(make_query("_ipp._tcp.local", TYPE_PTR))
    assert resp is not None
