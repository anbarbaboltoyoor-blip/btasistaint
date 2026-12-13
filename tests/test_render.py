"""تست رندر اسناد (PDF/عکس/متن)."""

import io

import pytest
from PIL import Image

from printbridge.platform_base import PrintError
from printbridge.render import (
    decode_text,
    render_document,
    render_text,
    sniff_format,
)


def make_pdf(pages: int = 1) -> bytes:
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    for i in range(pages):
        pdf.add_page()
        pdf.set_font("Helvetica", size=16)
        pdf.cell(0, 20, f"Hello Page {i + 1}")
    return bytes(pdf.output())


class TestSniff:
    def test_pdf(self):
        assert sniff_format(make_pdf()) == "application/pdf"

    def test_png(self):
        buf = io.BytesIO()
        Image.new("RGB", (4, 4), "red").save(buf, format="PNG")
        assert sniff_format(buf.getvalue()) == "image/png"

    def test_jpeg(self):
        buf = io.BytesIO()
        Image.new("RGB", (4, 4), "blue").save(buf, format="JPEG")
        assert sniff_format(buf.getvalue()) == "image/jpeg"

    def test_text(self):
        assert sniff_format("سلام دنیا".encode("utf-8")) == "text/plain"

    def test_unknown(self):
        assert sniff_format(b"\x00\x01\x02\x03random") is None


class TestDecodeText:
    def test_utf8(self):
        assert decode_text("فارسی".encode("utf-8")) == "فارسی"

    def test_utf8_bom(self):
        assert decode_text("﻿سلام".encode("utf-8")) == "سلام"

    def test_cp1256_fallback(self):
        # «سلام» در cp1256
        raw = "سلام".encode("cp1256")
        assert decode_text(raw) == "سلام"


class TestRender:
    def test_render_pdf(self):
        fmt, pages = render_document(make_pdf(2), None, "normal")
        assert fmt == "application/pdf"
        imgs = list(pages)
        assert len(imgs) == 2
        # نسبت A4
        w, h = imgs[0].size
        assert h > w
        assert 1.3 < h / w < 1.55
        # محتوای غیرسفید دارد
        colors = imgs[0].getcolors(maxcolors=100000)
        assert any(count > 0 and color != (255, 255, 255) for count, color in colors)

    def test_render_pdf_corrupt(self):
        with pytest.raises(PrintError):
            list(render_document(b"%PDF-1.4 broken", "application/pdf", "normal")[1])

    def test_render_image(self):
        buf = io.BytesIO()
        Image.new("RGB", (60, 40), (10, 150, 90)).save(buf, format="PNG")
        fmt, pages = render_document(buf.getvalue(), None, "normal")
        assert fmt == "image/png"
        imgs = list(pages)
        assert len(imgs) == 1
        assert imgs[0].size == (60, 40)

    def test_render_text_persian(self):
        text = "این یک متن آزمایشی فارسی است.\nEnglish line here.\nخط دوم فارسی."
        fmt, pages = render_document(text.encode("utf-8"), "text/plain", "normal")
        assert fmt == "text/plain"
        imgs = list(pages)
        assert len(imgs) >= 1
        # متن باید جوهر داشته باشد
        colors = imgs[0].getcolors(maxcolors=100000)
        dark = sum(c for c, col in colors if sum(col) < 400)
        assert dark > 50

    def test_render_text_pagination(self):
        text = "\n".join(f"سطر شماره {i} متن آزمایشی برای صفحه‌بندی" for i in range(400))
        fmt, pages = render_document(text.encode("utf-8"), "text/plain", "normal")
        imgs = list(pages)
        assert len(imgs) > 1

    def test_octet_stream_autosense(self):
        buf = io.BytesIO()
        Image.new("RGB", (20, 20), "white").save(buf, format="PNG")
        fmt, pages = render_document(buf.getvalue(), "application/octet-stream", "normal")
        assert fmt == "image/png"
        assert len(list(pages)) == 1

    def test_empty_file(self):
        with pytest.raises(PrintError):
            render_document(b"", None, "normal")

    def test_unsupported_format(self):
        with pytest.raises(PrintError):
            render_document(b"%!PS-Adobe", "application/postscript", "normal")


def test_render_text_helper_yields_at_least_one_page():
    pages = list(render_text("تک‌خطی".encode("utf-8"), "draft"))
    assert len(pages) == 1


def test_visible_ink_not_blank_page():
    """متن رندرشده باید تیره باشد — وگرنه خروجی چاپ صفحه سفید می‌شود."""
    pages = list(
        render_text("سلام دنیا — PrintBridge test123".encode("utf-8"), "draft")
    )
    assert pages, "صفحه‌ای تولید نشد"
    lo, _hi = pages[0].convert("L").getextrema()
    assert lo < 80, f"متن تیره نیست (min={lo}) — خروجی، صفحه سفید می‌شود"


def test_visible_ink_multi_page_pagination():
    text = ("\n".join(f"خط شماره {i} با متن فارسی" for i in range(80))).encode("utf-8")
    pages = list(render_text(text, "normal"))
    assert len(pages) >= 2, "صفحه‌بندی انجام نشد"
    for page in pages:
        lo, _hi = page.convert("L").getextrema()
        assert lo < 80
