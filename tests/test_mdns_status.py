"""تست وضعیت و اصلاحات mDNS (بدون نیاز به شبکه/پورت واقعی)."""

import struct

from printbridge import mdns as mdns_mod
from printbridge.mdns import MdnsResponder, encode_name


def test_mcast_ttl_is_255():
    # RFC 6762: گیرنده‌های سخت‌گیر (اندروید) بسته‌ی با TTL دیگر را رد می‌کنند
    assert mdns_mod.MCAST_TTL == 255
    assert mdns_mod.UNICAST_TTL == 255


def test_local_ipv4s_shape():
    ips = mdns_mod._local_ipv4s()
    assert isinstance(ips, list)
    assert all(isinstance(ip, str) for ip in ips)
    assert all(not ip.startswith("127.") for ip in ips)
    # بدون تکرار
    assert len(ips) == len(set(ips))


def test_status_before_start():
    r = MdnsResponder(hostname="pc", ip="192.168.1.5", port=8630)
    st = r.status()
    assert st["available"] is False
    assert st["port"] == 5353
    assert st["ip"] == "192.168.1.5"
    assert st["service"] == "PrintBridge._ipp._tcp.local"
    assert st["queries_seen"] == 0
    assert st["responses_sent"] == 0
    assert st["announcements_sent"] == 0


def _ptr_query(name: str = "_ipp._tcp.local") -> bytes:
    header = struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0)
    return header + encode_name(name) + struct.pack(">HH", 12, 1)


def test_query_counter_and_response():
    r = MdnsResponder(hostname="pc", ip="192.168.1.5", port=8630)
    # بدون سوکت: ارسال‌ها بی‌اثر می‌شوند ولی شمارش‌ها انجام می‌شوند
    r._handle_packet(_ptr_query(), ("192.168.1.9", 40000))
    assert r.queries_seen == 1
    assert r.responses_sent == 1
    assert r.announcements_sent == 0


def test_unmatched_query_counted_but_no_response():
    r = MdnsResponder(hostname="pc", ip="192.168.1.5", port=8630)
    r._handle_packet(_ptr_query("_http._tcp.local"), ("192.168.1.9", 40000))
    assert r.queries_seen == 1
    assert r.responses_sent == 0
