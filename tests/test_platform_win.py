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
            bmp = win32ui.CreateBitmap()
            bmp.CreateCompatibleBitmap(mem, 16, 16)
            old = mem.SelectObject(bmp)
            try:
                img = Image.new("RGB", (16, 16), (255, 0, 0))
                WindowsBackend._draw_image(mem, img, 16, 16, 0)
                color = mem.GetPixel(1, 1)
                assert color & 0xFF == 255        # قرمز
                assert (color >> 8) & 0xFF == 0   # سبز
                assert (color >> 16) & 0xFF == 0  # آبی
            finally:
                mem.SelectObject(old)
                try:
                    win32gui.DeleteObject(bmp.GetHandle())
                except Exception:
                    pass
        finally:
            mem.DeleteDC()
    finally:
        hDC.DeleteDC()
