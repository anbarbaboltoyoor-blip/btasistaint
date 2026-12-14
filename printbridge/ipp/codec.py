"""کدگذاری/کدگشایی پیام‌های IPP — مطابق RFC 8010."""

from __future__ import annotations

import struct
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Optional


class IppError(Exception):
    """پیام IPP خراب/نامعتبر."""


# ---------- تگ‌های گروه (delimiter) ----------
GRP_OPERATION = 0x01
GRP_JOB = 0x02
GRP_END = 0x03
GRP_PRINTER = 0x04
GRP_UNSUPPORTED = 0x05

# ---------- تگ‌های مقدار ----------
class VT:
    UNSUPPORTED = 0x10
    DEFAULT = 0x11
    UNKNOWN = 0x12
    NO_VALUE = 0x13
    INTEGER = 0x21
    BOOLEAN = 0x22
    ENUM = 0x23
    OCTET_STRING = 0x30
    DATE_TIME = 0x31
    RESOLUTION = 0x32
    RANGE_OF_INTEGER = 0x33
    BEG_COLLECTION = 0x34
    TEXT_WITH_LANGUAGE = 0x35
    NAME_WITH_LANGUAGE = 0x36
    END_COLLECTION = 0x37
    TEXT_WO_LANGUAGE = 0x41
    NAME_WO_LANGUAGE = 0x42
    KEYWORD = 0x44
    URI = 0x45
    URI_SCHEME = 0x46
    CHARSET = 0x47
    NATURAL_LANGUAGE = 0x48
    MIME_MEDIA_TYPE = 0x49
    MEMBER_ATTR_NAME = 0x4A


# ---------- عملیات و کدهای وضعیت ----------
class Op:
    PRINT_JOB = 0x0002
    PRINT_URI = 0x0003
    VALIDATE_JOB = 0x0004
    CREATE_JOB = 0x0005
    SEND_DOCUMENT = 0x0006
    SEND_URI = 0x0007
    CANCEL_JOB = 0x0008
    GET_JOB_ATTRIBUTES = 0x0009
    GET_JOBS = 0x000A
    GET_PRINTER_ATTRIBUTES = 0x000B
    HOLD_JOB = 0x000C
    RELEASE_JOB = 0x000D
    RESTART_JOB = 0x000E
    PAUSE_PRINTER = 0x0010
    RESUME_PRINTER = 0x0011
    PURGE_JOBS = 0x0012
    # PWG 5100.7 / CUPS — کلاینت‌های خانوادهٔ CUPS (اسپولر اندروید) استفاده می‌کنند
    CLOSE_JOB = 0x003B


class Status:
    OK = 0x0000
    OK_IGNORED_OR_SUBSTITUTED = 0x0001
    OK_CONFLICTING = 0x0002
    CLIENT_BAD_REQUEST = 0x0400
    CLIENT_FORBIDDEN = 0x0401
    CLIENT_NOT_AUTHENTICATED = 0x0402
    CLIENT_NOT_AUTHORIZED = 0x0403
    CLIENT_NOT_POSSIBLE = 0x0404
    CLIENT_TIMEOUT = 0x0405
    CLIENT_NOT_FOUND = 0x0406
    CLIENT_GONE = 0x0407
    CLIENT_ENTITY_TOO_LARGE = 0x0408
    CLIENT_VALUE_TOO_LONG = 0x0409
    CLIENT_DOC_FORMAT_NOT_SUPPORTED = 0x040A
    CLIENT_ATTRS_OR_VALUES_NOT_SUPPORTED = 0x040B
    CLIENT_URI_SCHEME_NOT_SUPPORTED = 0x040C
    CLIENT_CHARSET_NOT_SUPPORTED = 0x040D
    CLIENT_CONFLICTING_ATTRIBUTES = 0x040E
    CLIENT_COMPRESSION_NOT_SUPPORTED = 0x040F
    CLIENT_COMPRESSION_ERROR = 0x0410
    CLIENT_DOC_FORMAT_ERROR = 0x0411
    SERVER_INTERNAL_ERROR = 0x0500
    SERVER_OPERATION_NOT_SUPPORTED = 0x0501
    SERVER_SERVICE_UNAVAILABLE = 0x0502
    SERVER_VERSION_NOT_SUPPORTED = 0x0503
    SERVER_DEVICE_ERROR = 0x0504
    SERVER_TEMPORARY_ERROR = 0x0505
    SERVER_NOT_ACCEPTING_JOBS = 0x0506
    SERVER_BUSY = 0x0507
    SERVER_JOB_CANCELED = 0x0508


STATUS_NAMES = {
    Status.OK: "successful-ok",
    Status.OK_IGNORED_OR_SUBSTITUTED: "successful-ok-ignored-or-substituted-attributes",
    Status.OK_CONFLICTING: "successful-ok-conflicting-attributes",
    Status.CLIENT_BAD_REQUEST: "client-error-bad-request",
    Status.CLIENT_NOT_FOUND: "client-error-not-found",
    Status.CLIENT_NOT_POSSIBLE: "client-error-not-possible",
    Status.CLIENT_DOC_FORMAT_NOT_SUPPORTED: "client-error-document-format-not-supported",
    Status.CLIENT_ATTRS_OR_VALUES_NOT_SUPPORTED: "client-error-attributes-or-values-not-supported",
    Status.CLIENT_CHARSET_NOT_SUPPORTED: "client-error-charset-not-supported",
    Status.CLIENT_COMPRESSION_NOT_SUPPORTED: "client-error-compression-not-supported",
    Status.SERVER_INTERNAL_ERROR: "server-error-internal-error",
    Status.SERVER_OPERATION_NOT_SUPPORTED: "server-error-operation-not-supported",
    Status.SERVER_VERSION_NOT_SUPPORTED: "server-error-version-not-supported",
    Status.SERVER_NOT_ACCEPTING_JOBS: "server-error-not-accepting-jobs",
    Status.SERVER_BUSY: "server-error-busy",
}


# ---------- مدل داده ----------

@dataclass
class Attribute:
    name: str
    values: list[tuple[int, Any]] = field(default_factory=list)

    @property
    def value(self) -> Any:
        """اولین مقدار."""
        return self.values[0][1] if self.values else None

    @property
    def value_tag(self) -> int:
        return self.values[0][0] if self.values else 0

    def all_values(self) -> list[Any]:
        return [v for _, v in self.values]


@dataclass
class Group:
    tag: int
    attrs: "OrderedDict[str, Attribute]" = field(default_factory=OrderedDict)

    def get(self, name: str) -> Optional[Attribute]:
        return self.attrs.get(name)


@dataclass
class Message:
    version: tuple[int, int]
    code: int  # operation-id برای درخواست، status-code برای پاسخ
    request_id: int
    groups: list[Group] = field(default_factory=list)
    data: bytes = b""

    def group(self, tag: int) -> Optional[Group]:
        for g in self.groups:
            if g.tag == tag:
                return g
        return None

    @property
    def operation_attributes(self) -> Optional[Group]:
        return self.group(GRP_OPERATION)

    def op(self, name: str, default: Any = None) -> Any:
        """مقدار از گروه operation-attributes."""
        g = self.operation_attributes
        if g is None:
            return default
        attr = g.get(name)
        return attr.value if attr is not None else default

    def op_all(self, name: str) -> list[Any]:
        g = self.operation_attributes
        if g is None:
            return []
        attr = g.get(name)
        return attr.all_values() if attr is not None else []

    @property
    def is_request(self) -> bool:
        # درخواست‌ها operation-id بین 0x0001..0x0030 دارند؛ پاسخ‌ها status-code
        # (تفکیک از روی گروه‌ها هم ممکن است؛ اینجا صرفاً برای تشخیص ساده)
        return bool(self.groups)


# ---------- کدگشایی ----------

def _decode_value(vtag: int, raw: bytes) -> Any:
    if vtag in (VT.UNSUPPORTED, VT.DEFAULT, VT.UNKNOWN, VT.NO_VALUE):
        return None
    if vtag == VT.INTEGER or vtag == VT.ENUM:
        if len(raw) != 4:
            raise IppError(f"طول مقدار integer نادرست: {len(raw)}")
        return struct.unpack(">i", raw)[0]
    if vtag == VT.BOOLEAN:
        if len(raw) != 1:
            raise IppError("طول مقدار boolean نادرست")
        return raw[0] != 0
    if vtag == VT.RESOLUTION:
        if len(raw) != 9:
            raise IppError("طول مقدار resolution نادرست")
        hres, vres, units = struct.unpack(">iiB", raw)
        return (hres, vres, units)
    if vtag == VT.RANGE_OF_INTEGER:
        if len(raw) != 8:
            raise IppError("طول مقدار rangeOfInteger نادرست")
        lo, hi = struct.unpack(">ii", raw)
        return (lo, hi)
    if vtag in (VT.TEXT_WITH_LANGUAGE, VT.NAME_WITH_LANGUAGE):
        if len(raw) < 4:
            raise IppError("طول مقدار textWithLanguage نادرست")
        lang_len = struct.unpack(">H", raw[:2])[0]
        lang = raw[2 : 2 + lang_len].decode("utf-8", "replace")
        rest = raw[2 + lang_len :]
        text_len = struct.unpack(">H", rest[:2])[0]
        text = rest[2 : 2 + text_len].decode("utf-8", "replace")
        return (lang, text)
    if vtag == VT.END_COLLECTION:
        return None
    # رشته‌ها و بقیه‌ی موارد: خام یا utf-8
    if vtag in (
        VT.TEXT_WO_LANGUAGE,
        VT.NAME_WO_LANGUAGE,
        VT.KEYWORD,
        VT.URI,
        VT.URI_SCHEME,
        VT.CHARSET,
        VT.NATURAL_LANGUAGE,
        VT.MIME_MEDIA_TYPE,
        VT.MEMBER_ATTR_NAME,
    ):
        return raw.decode("utf-8", "replace")
    return bytes(raw)


def parse_message(buf: bytes) -> Message:
    if len(buf) < 8:
        raise IppError("پیام IPP خیلی کوتاه است")
    version = (buf[0], buf[1])
    code = struct.unpack(">H", buf[2:4])[0]
    request_id = struct.unpack(">i", buf[4:8])[0]

    msg = Message(version=version, code=code, request_id=request_id)
    pos = 8
    current_group: Optional[Group] = None
    last_attr: Optional[Attribute] = None
    # وضعیت داخل collection
    collection_stack: list[dict[str, Attribute]] = []
    pending_member_name: Optional[str] = None
    n = len(buf)

    while pos < n:
        tag = buf[pos]
        pos += 1

        if tag == GRP_END:
            break

        if tag < 0x10:  # تگ گروه
            current_group = Group(tag=tag)
            msg.groups.append(current_group)
            last_attr = None
            collection_stack.clear()
            pending_member_name = None
            continue

        # attribute-with-one-value یا additional-value
        if pos + 2 > n:
            raise IppError("ناقص: name-length")
        name_len = struct.unpack(">H", buf[pos : pos + 2])[0]
        pos += 2
        if pos + name_len > n:
            raise IppError("ناقص: name")
        name_bytes = buf[pos : pos + name_len]
        pos += name_len
        if pos + 2 > n:
            raise IppError("ناقص: value-length")
        value_len = struct.unpack(">H", buf[pos : pos + 2])[0]
        pos += 2
        if pos + value_len > n:
            raise IppError("ناقص: value")
        raw_value = buf[pos : pos + value_len]
        pos += value_len

        if name_len == 0:
            # بدون نام: additional value / عضو collection
            if collection_stack:
                top = collection_stack[-1]
                if tag == VT.MEMBER_ATTR_NAME:
                    # نام عضو جدید (ممکن است خالی باشد → ادامه‌ی عضو قبلی)
                    member_name = raw_value.decode("utf-8", "replace")
                    if member_name:
                        pending_member_name = member_name
                        top.setdefault(member_name, Attribute(name=member_name))
                        last_attr = top[member_name]
                    # اگر خالی بود: مقدار بعدی به عضو قبلی می‌رود
                elif tag == VT.BEG_COLLECTION:
                    # collection تودرتو
                    sub: dict = {}
                    if last_attr is not None:
                        last_attr.values.append((tag, sub))
                    collection_stack.append(sub)
                    last_attr = None
                elif tag == VT.END_COLLECTION:
                    collection_stack.pop()
                    last_attr = None
                else:
                    # مقدار عضو
                    if last_attr is not None:
                        last_attr.values.append((tag, _decode_value(tag, raw_value)))
                continue
            if last_attr is None or current_group is None:
                raise IppError("مقدار بدون نام، بدون صفت قبلی")
            last_attr.values.append((tag, _decode_value(tag, raw_value)))
            continue

        # نام‌دار: صفت جدید
        name = name_bytes.decode("utf-8", "replace")
        if current_group is None:
            raise IppError("صفت خارج از گروه")
        if tag == VT.BEG_COLLECTION:
            attr = Attribute(name=name, values=[(tag, {})])
            current_group.attrs[name] = attr
            last_attr = attr
            collection_stack.append(attr.values[0][1])
            pending_member_name = None
            continue
        if tag == VT.END_COLLECTION:
            if collection_stack:
                collection_stack.pop()
            last_attr = None
            pending_member_name = None
            continue

        if collection_stack:
            # نام‌دار داخل collection (نادر): به‌عنوان عضو جدید
            top = collection_stack[-1]
            attr = Attribute(name=name, values=[(tag, _decode_value(tag, raw_value))])
            top[name] = attr
            last_attr = attr
            continue

        if name in current_group.attrs:
            # تکرار نام در یک گروه → نامعتبر؛ برای سازگاری ادغام می‌کنیم
            attr = current_group.attrs[name]
            attr.values.append((tag, _decode_value(tag, raw_value)))
        else:
            attr = Attribute(name=name, values=[(tag, _decode_value(tag, raw_value))])
            current_group.attrs[name] = attr
        last_attr = attr

    msg.data = buf[pos:]
    return msg


# ---------- کدگذاری ----------

def encode_value(vtag: int, value: Any) -> bytes:
    if vtag in (VT.UNSUPPORTED, VT.DEFAULT, VT.UNKNOWN, VT.NO_VALUE):
        return b""
    if vtag in (VT.INTEGER, VT.ENUM):
        return struct.pack(">i", int(value))
    if vtag == VT.BOOLEAN:
        return b"\x01" if value else b"\x00"
    if vtag == VT.RESOLUTION:
        hres, vres, units = value
        return struct.pack(">iiB", int(hres), int(vres), int(units))
    if vtag == VT.RANGE_OF_INTEGER:
        lo, hi = value
        return struct.pack(">ii", int(lo), int(hi))
    if vtag in (VT.TEXT_WITH_LANGUAGE, VT.NAME_WITH_LANGUAGE):
        lang, text = value
        lang_b = lang.encode("utf-8")
        text_b = text.encode("utf-8")
        return struct.pack(">H", len(lang_b)) + lang_b + struct.pack(">H", len(text_b)) + text_b
    if vtag == VT.END_COLLECTION:
        return b""
    if isinstance(value, bytes):
        return value
    return str(value).encode("utf-8")


class ResponseBuilder:
    """ساخت پاسخ IPP (همیشه با گروه operation شروع می‌شود)."""

    def __init__(self, version: tuple[int, int], request_id: int, status: int):
        self.version = version
        self.request_id = request_id
        self.status = status
        self._groups: list[tuple[int, list[tuple[Optional[str], int, Any]]]] = []
        self._current: Optional[list[tuple[Optional[str], int, Any]]] = None
        self._last_name: Optional[str] = None

    def start_group(self, tag: int) -> "ResponseBuilder":
        self._current = []
        self._groups.append((tag, self._current))
        self._last_name = None
        return self

    def add(self, name: str, value: Any, vtag: int) -> "ResponseBuilder":
        """افزودن صفت؛ تکرار متوالی نام → مقدار اضافه (name-length صفر)."""
        if self._current is None:
            self.start_group(GRP_OPERATION)
        if self._last_name == name:
            self._current.append((None, vtag, value))
        else:
            self._current.append((name, vtag, value))
            self._last_name = name
        return self

    def add_all(self, name: str, values: list[Any], vtag: int) -> "ResponseBuilder":
        for v in values:
            self.add(name, v, vtag)
        return self

    def to_bytes(self) -> bytes:
        out = bytearray()
        out += bytes(self.version)
        out += struct.pack(">H", self.status)
        out += struct.pack(">i", self.request_id)
        for tag, attrs in self._groups:
            out.append(tag)
            for name, vtag, value in attrs:
                name_b = b"" if name is None else name.encode("utf-8")
                val_b = encode_value(vtag, value)
                out.append(vtag)
                out += struct.pack(">H", len(name_b))
                out += name_b
                out += struct.pack(">H", len(val_b))
                out += val_b
        out.append(GRP_END)
        return bytes(out)
