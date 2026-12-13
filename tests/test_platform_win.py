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
def test_gdi_full_print_job_to_file(tmp_path):
    """چاپ GDI کامل با pywin32 واقعی — روی runner ویندوز CI اجرا می‌شود.

    قبلاً با 'PyCDC' object has no attribute 'CreateDC' شکست می‌خورد.
    یک شغل واقعی به پرینتر PDF می‌زنیم (خروجی فایل → بدون دیالوگ) و رنگ
    وسط صفحه را از PDF خروجی می‌خوانیم تا ترسیم روی DC پرینتر راستی‌آزمایی شود.
    """
    import threading

    import pypdfium2 as pdfium
    import win32con
    import win32print
    import win32ui
    from PIL import Image

    # runner پرینتر پیش‌فرض ندارد؛ پرینتر PDF را از لیست انتخاب می‌کنیم
    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    try:
        printers_raw = win32print.EnumPrinters(flags, None, 2)
    except Exception:
        printers_raw = win32print.EnumPrinters(flags)
    names = [WindowsBackend._item_name(i) for i in printers_raw]
    name = next((n for n in names if n and "pdf" in n.lower()), None) or next(
        (n for n in names if n), None
    )
    assert name, "روی runner هیچ پرینتری پیدا نشد"

    out = tmp_path / "gdi-test.pdf"
    errors = []

    def job():
        hDC = win32ui.CreateDC()
        try:
            WindowsBackend._create_printer_dc(hDC, name)
            assert hDC.GetDeviceCaps(win32con.HORZRES) > 0
            # StartDoc با فایل خروجی → پورت PORTPROMPT دیالوگ ذخیره باز نمی‌کند
            hDC.StartDoc("PrintBridge GDI test", str(out))
            try:
                hDC.StartPage()
                # مثل print_pages: ترسیم روی کل ناحیه چاپ‌پذیر
                horz = hDC.GetDeviceCaps(win32con.HORZRES)
                vert = hDC.GetDeviceCaps(win32con.VERTRES)
                margin = max(4, int(min(horz, vert) * 0.01))
                img = Image.new("RGB", (400, 300), (255, 0, 0))
                WindowsBackend._draw_image(
                    hDC, img, horz - 2 * margin, vert - 2 * margin, margin
                )
                hDC.EndPage()
            finally:
                hDC.EndDoc()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            hDC.DeleteDC()

    t = threading.Thread(target=job, daemon=True)
    t.start()
    t.join(timeout=20)
    assert not t.is_alive(), "چاپ GDI بیش از ۲۰ ثانیه گیر کرد (احتمال دیالوگ پنهان)"
    assert not errors, f"خطای GDI: {errors[0]!r}"

    assert out.exists() and out.stat().st_size > 100, "فایل خروجی چاپ ساخته نشد"

    doc = pdfium.PdfDocument(str(out))
    try:
        assert len(doc) >= 1, "PDF خروجی صفحه ندارد"
        pil = doc[0].render(scale=1).to_pil().convert("RGB")
        # نمونه‌گیری شبکه‌ای: دست‌کم یک ناحیه قرمز باید دیده شود
        reds = 0
        for fx in (0.15, 0.3, 0.5, 0.7, 0.85):
            for fy in (0.15, 0.3, 0.5, 0.7, 0.85):
                px = pil.getpixel((int(pil.width * fx), int(pil.height * fy)))
                if px[0] > 180 and px[1] < 90 and px[2] < 90:
                    reds += 1
        assert reds >= 3, f"ناحیه قرمز چاپ‌شده پیدا نشد (reds={reds}, size={pil.size})"
    finally:
        doc.close()
