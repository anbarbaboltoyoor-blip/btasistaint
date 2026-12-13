"""تست کدگذاری/کدگشایی IPP با بردارهای RFC 8010."""

import struct

import pytest

from printbridge.ipp import codec
from printbridge.ipp.codec import (
    GRP_END,
    GRP_JOB,
    GRP_OPERATION,
    GRP_PRINTER,
    GRP_UNSUPPORTED,
    Attribute,
    IppError,
    Op,
    ResponseBuilder,
    Status,
    VT,
    parse_message,
)


def build_request(op, req_id=1, version=(2, 0), groups=None, data=b""):
    b = ResponseBuilder(version, req_id, op)
    for tag, items in (groups or [(GRP_OPERATION, [])]):
        b.start_group(tag)
        for name, value, vtag in items:
            b.add(name, value, vtag)
    return b.to_bytes() + data


class TestBuilderParserRoundTrip:
    def test_basic_response(self):
        b = ResponseBuilder((1, 1), 42, Status.OK)
        b.start_group(GRP_OPERATION)
        b.add("attributes-charset", "utf-8", VT.CHARSET)
        b.add("attributes-natural-language", "en", VT.NATURAL_LANGUAGE)
        b.add("status-message", "successful-ok", VT.TEXT_WO_LANGUAGE)
        raw = b.to_bytes()

        msg = parse_message(raw)
        assert msg.version == (1, 1)
        assert msg.code == Status.OK
        assert msg.request_id == 42
        op = msg.operation_attributes
        assert op.get("attributes-charset").value == "utf-8"
        assert op.get("attributes-natural-language").value == "en"
        assert msg.data == b""

    def test_multi_value_additional_encoding(self):
        b = ResponseBuilder((2, 0), 1, Status.OK)
        b.start_group(GRP_PRINTER)
        b.add_all("ipp-versions-supported", ["1.0", "1.1", "2.0"], VT.KEYWORD)
        raw = b.to_bytes()

        # مقدارهای اضافه باید name-length صفر داشته باشند
        # ساختار: هدر8 + تگ گروه 1 + (تگ+2+نام+2+مقدار) + (تگ+2+0+2+مقدار)*2 + end
        first_name = b"ipp-versions-supported"
        expected_len = (
            8 + 1 + (1 + 2 + len(first_name) + 2 + 3) + (1 + 2 + 0 + 2 + 3) * 2 + 1
        )
        assert len(raw) == expected_len

        msg = parse_message(raw)
        attr = msg.group(GRP_PRINTER).get("ipp-versions-supported")
        assert attr.all_values() == ["1.0", "1.1", "2.0"]

    def test_integer_boolean_enum_range(self):
        b = ResponseBuilder((1, 1), 7, Status.OK)
        b.start_group(GRP_JOB)
        b.add("job-id", 147, VT.INTEGER)
        b.add("job-state", 3, VT.ENUM)
        b.add("printer-is-accepting-jobs", True, VT.BOOLEAN)
        b.add("copies-supported", (1, 99), VT.RANGE_OF_INTEGER)
        msg = parse_message(b.to_bytes())
        g = msg.group(GRP_JOB)
        assert g.get("job-id").value == 147
        assert g.get("job-state").value == 3
        assert g.get("printer-is-accepting-jobs").value is True
        assert g.get("copies-supported").value == (1, 99)

    def test_out_of_band_unsupported(self):
        b = ResponseBuilder((1, 1), 1, Status.CLIENT_ATTRS_OR_VALUES_NOT_SUPPORTED)
        b.start_group(GRP_OPERATION)
        b.add("attributes-charset", "utf-8", VT.CHARSET)
        b.add("attributes-natural-language", "en", VT.NATURAL_LANGUAGE)
        b.start_group(GRP_UNSUPPORTED)
        b.add("sides", None, VT.UNSUPPORTED)
        msg = parse_message(b.to_bytes())
        uns = msg.group(GRP_UNSUPPORTED)
        assert uns.get("sides").value is None
        assert uns.get("sides").value_tag == VT.UNSUPPORTED

    def test_document_data_after_end_tag(self):
        b = ResponseBuilder((2, 0), 3, Op.PRINT_JOB)
        b.start_group(GRP_OPERATION)
        b.add("attributes-charset", "utf-8", VT.CHARSET)
        raw = b.to_bytes() + b"%PDF-1.4 fake"
        msg = parse_message(raw)
        assert msg.data == b"%PDF-1.4 fake"

    def test_utf8_values(self):
        b = ResponseBuilder((1, 1), 1, Status.OK)
        b.start_group(GRP_JOB)
        b.add("job-name", "گزارش فارسی.pdf", VT.NAME_WO_LANGUAGE)
        msg = parse_message(b.to_bytes())
        assert msg.group(GRP_JOB).get("job-name").value == "گزارش فارسی.pdf"


class TestRfcExampleVectors:
    def test_rfc8010_print_job_failure_example(self):
        """بردار A.3 از RFC 8010 (بخشی از پاسخ خطای Print-Job)."""
        raw = bytearray()
        raw += b"\x01\x01"  # version 1.1
        raw += struct.pack(">H", 0x040B)  # client-error-attributes-or-values-not-supported
        raw += struct.pack(">i", 1)  # request-id
        raw.append(GRP_OPERATION)
        # attributes-charset utf-8
        raw.append(VT.CHARSET)
        raw += struct.pack(">H", len(b"attributes-charset"))
        raw += b"attributes-charset"
        raw += struct.pack(">H", 5)
        raw += b"utf-8"
        # attributes-natural-language en-us
        raw.append(VT.NATURAL_LANGUAGE)
        raw += struct.pack(">H", len(b"attributes-natural-language"))
        raw += b"attributes-natural-language"
        raw += struct.pack(">H", 5)
        raw += b"en-us"
        # status-message
        raw.append(VT.TEXT_WO_LANGUAGE)
        raw += struct.pack(">H", len(b"status-message"))
        raw += b"status-message"
        msg_text = b"client-error-attributes-or-values-not-supported"
        raw += struct.pack(">H", len(msg_text))
        raw += msg_text
        # unsupported group: copies=20, sides=unsupported
        raw.append(GRP_UNSUPPORTED)
        raw.append(VT.INTEGER)
        raw += struct.pack(">H", 6)
        raw += b"copies"
        raw += struct.pack(">H", 4)
        raw += struct.pack(">i", 20)
        raw.append(VT.UNSUPPORTED)
        raw += struct.pack(">H", 5)
        raw += b"sides"
        raw += struct.pack(">H", 0)
        raw.append(GRP_END)

        m = parse_message(bytes(raw))
        assert m.version == (1, 1)
        assert m.code == 0x040B
        assert m.request_id == 1
        assert m.op("status-message") == "client-error-attributes-or-values-not-supported"
        uns = m.group(GRP_UNSUPPORTED)
        assert uns.get("copies").value == 20
        assert uns.get("sides").value is None
        assert uns.get("sides").value_tag == VT.UNSUPPORTED

    def test_rfc_job_group_example(self):
        """گروه job از مثال A.2 (job-id=147، job-state=pending)."""
        raw = bytearray()
        raw += b"\x01\x01"
        raw += struct.pack(">H", 0x0000)
        raw += struct.pack(">i", 1)
        raw.append(GRP_JOB)
        raw.append(VT.INTEGER)
        raw += struct.pack(">H", 6)
        raw += b"job-id"
        raw += struct.pack(">H", 4)
        raw += struct.pack(">i", 147)
        raw.append(VT.URI)
        uri = b"ipp://printer.example.com/ipp/print/pinetree/147"
        raw += struct.pack(">H", 7)
        raw += b"job-uri"
        raw += struct.pack(">H", len(uri))
        raw += uri
        raw.append(VT.ENUM)
        raw += struct.pack(">H", 9)
        raw += b"job-state"
        raw += struct.pack(">H", 4)
        raw += struct.pack(">i", 3)
        raw.append(GRP_END)

        m = parse_message(bytes(raw))
        g = m.group(GRP_JOB)
        assert g.get("job-id").value == 147
        assert g.get("job-state").value == 3
        assert g.get("job-uri").value.startswith("ipp://")


class TestCollectionParsing:
    def _collection_bytes(self):
        """media-col با یک عضوی ساده."""
        raw = bytearray()
        raw += b"\x02\x00"  # version 2.0
        raw += struct.pack(">H", Op.PRINT_JOB)
        raw += struct.pack(">i", 1)
        raw.append(GRP_JOB)
        # صفت collection: media-col
        raw.append(VT.BEG_COLLECTION)
        raw += struct.pack(">H", 9)
        raw += b"media-col"
        raw += struct.pack(">H", 0)
        # عضو: media-type=stationery
        raw.append(VT.MEMBER_ATTR_NAME)
        raw += struct.pack(">H", 0)
        mt = b"media-type"
        raw += struct.pack(">H", len(mt))
        raw += mt
        raw.append(VT.KEYWORD)
        raw += struct.pack(">H", 0)
        val = b"stationery"
        raw += struct.pack(">H", len(val))
        raw += val
        # عضو دوم: media-size (collection تودرتو)
        raw.append(VT.MEMBER_ATTR_NAME)
        raw += struct.pack(">H", 0)
        ms = b"media-size"
        raw += struct.pack(">H", len(ms))
        raw += ms
        raw.append(VT.BEG_COLLECTION)
        raw += struct.pack(">H", 0)
        raw += struct.pack(">H", 0)
        raw.append(VT.MEMBER_ATTR_NAME)
        raw += struct.pack(">H", 0)
        xd = b"x-dimension"
        raw += struct.pack(">H", len(xd))
        raw += xd
        raw.append(VT.INTEGER)
        raw += struct.pack(">H", 0)
        raw += struct.pack(">H", 4)
        raw += struct.pack(">i", 210000)
        raw.append(VT.END_COLLECTION)
        raw += struct.pack(">H", 0)
        raw += struct.pack(">H", 0)
        # پایان collection اصلی
        raw.append(VT.END_COLLECTION)
        raw += struct.pack(">H", 0)
        raw += struct.pack(">H", 0)
        raw.append(GRP_END)
        return bytes(raw)

    def test_parse_nested_collection(self):
        m = parse_message(self._collection_bytes())
        attr = m.group(GRP_JOB).get("media-col")
        coll = attr.value
        assert isinstance(coll, dict)
        assert coll["media-type"].value == "stationery"
        size = coll["media-size"].value
        assert isinstance(size, dict)
        assert size["x-dimension"].value == 210000


class TestErrors:
    def test_truncated_message(self):
        with pytest.raises(IppError):
            parse_message(b"\x02\x00")

    def test_truncated_value(self):
        raw = bytearray(b"\x02\x00\x00\x0b\x00\x00\x00\x01")
        raw.append(GRP_OPERATION)
        raw.append(VT.CHARSET)
        raw += struct.pack(">H", 5)
        raw += b"chars"  # name-length درست اما نام کامل نیست
        # ناقص: value-length اعلام می‌شود ولی مقدار ندارد
        raw += struct.pack(">H", 10)
        raw += b"ab"
        with pytest.raises(IppError):
            parse_message(bytes(raw))
