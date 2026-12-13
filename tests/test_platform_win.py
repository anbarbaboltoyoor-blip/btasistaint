"""تست استخراج نام پرینتر از خروجی EnumPrinters — بدون نیاز به ویندوز/pywin32."""

import sys

import pytest

from printbridge.platform_win import WindowsBackend


def test_name_from_level2_dict():
    # خروجی واقعی EnumPrinters با level=2
    item = {
        "pPrinterName": "Microsoft Print to PDF",
        "pPortName": "PORTPROMPT:",
        "pDriverName": "Microsoft Print To PDF",
        "Status": 0,
        "cJobs": 0,
    }
    assert WindowsBackend._item_name(item) == "Microsoft Print to PDF"


def test_name_from_level2_dict_fallback_keys():
    assert WindowsBackend._item_name({"Name": "HP LaserJet"}) == "HP LaserJet"
    assert WindowsBackend._item_name({"name": "Canon"}) == "Canon"
    assert WindowsBackend._item_name({"pName": "Old Key"}) == "Old Key"


def test_name_from_level1_tuple():
    # سطح ۱: (flags, description, name, comment) — نام در ایندکس ۲
    item = (2, "Local printer", "Brother DCP-7065DN", "")
    assert WindowsBackend._item_name(item) == "Brother DCP-7065DN"


def test_name_missing_values():
    assert WindowsBackend._item_name({}) == ""
    assert WindowsBackend._item_name(()) == ""
    assert WindowsBackend._item_name(None) == ""


@pytest.mark.skipif(sys.platform != "win32", reason="GDI فقط روی ویندوز اجرا می‌شود")
def test_gdi_create_printer_dc_and_draw():
    """مسیر چاپ GDI با pywin32 واقعی — روی runner ویندوز CI اجرا می‌شود.

    قبلاً با 'PyCDC' object has no attribute 'CreateDC' شکست می‌خورد؛
    حالا باید CreatePrinterDC + LoadPPMFile/Paint بدون خطا کار کنند.
    """
    import win32con
    import win32gui
    import win32print
    import win32ui
    from PIL import Image

    # runner معمولاً پرینتر پیش‌فرض ندارد؛ از لیست، اولین پرینتر را برمی‌داریم
    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    try:
        raw = win32print.EnumPrinters(flags, None, 2)
    except Exception:
        raw = win32print.EnumPrinters(flags)
    name = next((n for n in (WindowsBackend._item_name(i) for i in raw) if n), None)
    assert name, "روی runner هیچ پرینتری پیدا نشد"

    hDC = win32ui.CreateDC()
    assert WindowsBackend._create_printer_dc(hDC, name)
    try:
        assert hDC.GetDeviceCaps(win32con.HORZRES) > 0

        mem = hDC.CreateCompatibleDC()
        try:
            import io

            img = Image.new("RGB", (16, 16), (255, 0, 0))
            raw = img.tobytes("raw", "RGB")

            # پروب ۱: LoadPPMFile — بایت خام (asString=1؛ حالت پیش‌فرض ساین‌دار است)
            probe = win32ui.CreateBitmap()
            probe.LoadPPMFile(io.BytesIO(raw), (16, 16))
            bits = probe.GetBitmapBits(1)
            assert any(b == 255 for b in bits), "probe1: LoadPPMFile red not found"
            win32gui.DeleteObject(probe.GetHandle())

            def paint_check(draw):
                """ترسیم روی bitmap هدف تازه و خواندن پیکسل وسط."""
                target = win32ui.CreateBitmap()
                target.CreateCompatibleBitmap(mem, 16, 16)
                old = mem.SelectObject(target)
                try:
                    draw()
                    return mem.GetPixel(3, 3)
                finally:
                    mem.SelectObject(old)
                    win32gui.DeleteObject(target.GetHandle())

            # پروب ۲: Paint مستقیم (بدون _draw_image)
            src = win32ui.CreateBitmap()
            src.LoadPPMFile(io.BytesIO(raw), (16, 16))
            try:
                c_direct = paint_check(
                    lambda: src.Paint(
                        mem, (0, 0, 16, 16), (0, 0, 16, 16), win32con.SRCCOPY
                    )
                )
            finally:
                win32gui.DeleteObject(src.GetHandle())

            # پروب ۳: مسیر کامل _draw_image
            c_draw = paint_check(
                lambda: WindowsBackend._draw_image(mem, img, 16, 16, 0)
            )

            assert c_direct == 0x000000FF, f"direct Paint: 0x{c_direct:08X}"
            assert c_draw == 0x000000FF, f"_draw_image: 0x{c_draw:08X}"
        finally:
            mem.DeleteDC()
    finally:
        hDC.DeleteDC()
