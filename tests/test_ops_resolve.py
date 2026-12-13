"""تست انتخاب پرینتر از مسیر printer-uri (چاپ تک‌تک از لیست اندروید)."""

from urllib.parse import quote

from printbridge.ipp import codec
from printbridge.ipp.codec import GRP_OPERATION, Op, VT, parse_message
from printbridge.ipp.ops import IppHandler
from printbridge.jobs import JobManager
from printbridge.platform_stub import StubBackend

DEFAULT_NAME = "PDF-Writer (ساختگی)"
OTHER_NAME = "Label-Printer (ساختگی)"


def build_request(op, groups):
    b = codec.ResponseBuilder((2, 0), 1, op)
    for tag, items in groups:
        b.start_group(tag)
        for name, value, vtag in items:
            b.add(name, value, vtag)
    return b.to_bytes()


def op_attrs(extra):
    items = [
        ("attributes-charset", "utf-8", VT.CHARSET),
        ("attributes-natural-language", "en-us", VT.NATURAL_LANGUAGE),
    ]
    items.extend(extra)
    return (GRP_OPERATION, items)


def make_handler(tmp_path, target=""):
    backend = StubBackend(tmp_path / "out")
    jobs = JobManager(backend, max_upload_bytes=1024 * 1024)
    handler = IppHandler(
        jobs, backend, host_provider=lambda: ("h", "192.168.1.10", 8630)
    )
    handler.target_printer = target
    return handler


def resolve(handler, uri):
    raw = build_request(Op.PRINT_JOB, [op_attrs([("printer-uri", uri, VT.URI)])])
    return handler._resolve_printer(parse_message(raw))


def test_uri_path_selects_printer_with_spaces_and_persian(tmp_path):
    handler = make_handler(tmp_path)
    uri = "ipp://h:8630/printers/" + quote(DEFAULT_NAME, safe="")
    assert resolve(handler, uri) == DEFAULT_NAME


def test_uri_path_wins_over_configured_target(tmp_path):
    handler = make_handler(tmp_path, target=OTHER_NAME)
    uri = "ipp://h:8630/printers/" + quote(DEFAULT_NAME, safe="")
    assert resolve(handler, uri) == DEFAULT_NAME


def test_unknown_printer_in_path_returns_none(tmp_path):
    handler = make_handler(tmp_path, target=OTHER_NAME)
    uri = "ipp://h:8630/printers/" + quote("NoSuchPrinter", safe="")
    assert resolve(handler, uri) is None


def test_target_used_when_path_is_umbrella(tmp_path):
    handler = make_handler(tmp_path, target=OTHER_NAME)
    assert resolve(handler, "ipp://h:8630/ipp/print") == OTHER_NAME


def test_default_printer_when_no_target(tmp_path):
    handler = make_handler(tmp_path)
    assert resolve(handler, "ipp://h:8630/ipp/print") == DEFAULT_NAME
