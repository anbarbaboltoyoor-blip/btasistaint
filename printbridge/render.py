"""تبدیل سند (PDF / عکس / متن) به صفوحه‌های تصویری برای چاپ."""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Iterator, Optional

from PIL import Image, ImageDraw, ImageFont

from .platform_base import PrintError

# نگاشت کیفیت چاپ به DPI رندر
QUALITY_DPI = {"draft": 110, "normal": 150, "high": 300}

SUPPORTED_FORMATS = [
    "application/pdf",
    "image/jpeg",
    "image/png",
    "image/gif",
    "image/bmp",
    "image/webp",
    "text/plain",
    "application/octet-stream",
]

# A4 در میلی‌متر
A4_W_MM, A4_H_MM = 210.0, 297.0

_FONT_CANDIDATES = [
    # ویندوز
    r"C:\Windows\Fonts\tahoma.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\calibri.ttf",
    r"C:\Windows\Fonts\verdana.ttf",
    # لینوکس (توسعه)
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
]

_cached_font_path: Optional[str] = None


def find_font(size: int) -> ImageFont.FreeTypeFont:
    global _cached_font_path
    if _cached_font_path is None:
        for path in _FONT_CANDIDATES:
            if Path(path).exists():
                _cached_font_path = path
                break
    if _cached_font_path:
        try:
            return ImageFont.truetype(_cached_font_path, size)
        except OSError:
            pass
    return ImageFont.load_default()


def sniff_format(data: bytes) -> Optional[str]:
    """قالب سند را از بایت‌های ابتدایی حدس می‌زند."""
    if data[:4] == b"%PDF":
        return "application/pdf"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"GIF8":
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:2] == b"BM":
        return "image/bmp"
    if data[:2] == b"%!":  # PostScript — پشتیبانی نمی‌شود
        return None
    try:
        sample = data[:4096].decode("utf-8")
    except UnicodeDecodeError:
        return None
    # وجود کنترل‌کاراکترهای غیرمتنی یعنی باینری است
    if re.search(r"[\x00-\x08\x0b\x0e-\x1f]", sample):
        return None
    return "text/plain"


def decode_text(data: bytes) -> str:
    for codec in ("utf-8-sig", "cp1256", "latin-1"):
        try:
            return data.decode(codec)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _shape(text: str) -> str:
    """شکل‌دهی متن عربی/فارسی + الگوریتم دوجهته (برای رندر با Pillow)."""
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display

        reshaped = arabic_reshaper.reshape(text)
        try:
            return get_display(reshaped, base_dir="R")
        except TypeError:
            return get_display(reshaped)
    except Exception:
        return text


def _dpi_for_quality(quality: str) -> int:
    return QUALITY_DPI.get(quality, QUALITY_DPI["normal"])


def render_pdf(data: bytes, quality: str) -> Iterator[Image.Image]:
    import pypdfium2 as pdfium

    dpi = _dpi_for_quality(quality)
    scale = dpi / 72.0
    try:
        doc = pdfium.PdfDocument(data)
    except Exception as exc:  # PDF خراب
        raise PrintError(f"PDF قابل باز نیست: {exc}") from exc
    try:
        count = len(doc)
        if count == 0:
            raise PrintError("PDF خالی است")
        for i in range(count):
            page = doc[i]
            try:
                bitmap = page.render(scale=scale)
                img = bitmap.to_pil().convert("RGB")
            finally:
                page.close()
            yield img
    finally:
        doc.close()


def render_image(data: bytes, fmt: str, quality: str) -> Iterator[Image.Image]:
    dpi = _dpi_for_quality(quality)
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as exc:
        raise PrintError(f"عکس قابل باز نیست: {exc}") from exc
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    elif img.mode == "L":
        img = img.convert("RGB")

    # محدودکردن ابعاد خیلی بزرگ (حافظه/سرعت)
    max_side = int(dpi * 17)  # حدود ۱۷ اینچ
    if max(img.size) > max_side:
        ratio = max_side / max(img.size)
        img = img.resize(
            (max(1, int(img.width * ratio)), max(1, int(img.height * ratio))),
            Image.LANCZOS,
        )
    yield img


def _wrap_line(draw: ImageDraw.ImageDraw, text: str, font, max_width: float) -> list[str]:
    words = text.split(" ")
    lines: list[str] = []
    current = ""
    for word in words:
        trial = word if not current else current + " " + word
        if draw.textlength(trial, font=font) <= max_width or not current:
            current = trial
            # شکستن کلمه‌ی خیلی بلند
            while draw.textlength(current, font=font) > max_width and len(current) > 1:
                cut = len(current) - 1
                while cut > 1 and draw.textlength(current[:cut] + "-", font=font) > max_width:
                    cut -= 1
                lines.append(current[:cut] + "-")
                current = current[cut:]
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [""]


def render_text(data: bytes, quality: str) -> Iterator[Image.Image]:
    """متن (فارسی/انگلیسی) را صفحه‌بندی و رندر می‌کند."""
    dpi = _dpi_for_quality(quality)
    text = decode_text(data)

    page_w = int(A4_W_MM / 25.4 * dpi)
    page_h = int(A4_H_MM / 25.4 * dpi)
    margin = int(15.0 / 25.4 * dpi)

    font_size = max(10, int(11 * dpi / 72))
    font = find_font(font_size)
    line_spacing = 1.45
    try:
        ascent, descent = font.getmetrics()
        line_h = int((ascent + descent) * line_spacing)
    except Exception:
        line_h = int(font_size * line_spacing)

    def new_page() -> tuple[Image.Image, ImageDraw.ImageDraw, int]:
        img = Image.new("RGB", (page_w, page_h), "white")
        draw = ImageDraw.Draw(img)
        return img, draw, margin

    img, draw, y = new_page()

    for paragraph in text.replace("\r\n", "\n").split("\n"):
        if paragraph == "\f":
            yield img
            img, draw, y = new_page()
            continue
        shaped = _shape(paragraph)
        for raw_line in _wrap_line(draw, shaped, font, page_w - 2 * margin):
            if y + line_h > page_h - margin:
                yield img
                img, draw, y = new_page()
            # راست‌چین برای متن فارسی
            line_w = draw.textlength(raw_line, font=font)
            x = page_w - margin - line_w  # راست‌چین
            draw.text((x, y), raw_line, font=font, fill="black")
            y += line_h
        y += int(line_h * 0.3)

    yield img


def render_document(
    data: bytes, fmt: Optional[str], quality: str
) -> tuple[str, Iterator[Image.Image]]:
    """سند را بر اساس قالب (یا حدس خودکار) رندر می‌کند.

    خروجی: (قالب تشخیص‌داده‌شده، ایتراتور صفحات)
    """
    if not data:
        raise PrintError("فایل خالی است")
    quality = quality if quality in QUALITY_DPI else "normal"
    detected = sniff_format(data)
    if fmt in (None, "", "application/octet-stream"):
        fmt = detected
    if fmt is None:
        raise PrintError("قالب فایل پشتیبانی نمی‌شود")

    if fmt == "application/pdf":
        return fmt, render_pdf(data, quality)
    if fmt.startswith("image/"):
        return fmt, render_image(data, fmt, quality)
    if fmt == "text/plain":
        return fmt, render_text(data, quality)
    # قالب اعلام‌شده پشتیبانی نمی‌شود؛ اگر محتوا قابل تشخیص است با آن ادامه بده
    if detected and detected != fmt:
        return render_document(data, detected, quality)
    raise PrintError(f"قالب «{fmt}» پشتیبانی نمی‌شود")
