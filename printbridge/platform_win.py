"""پیاده‌سازی ویندوز: فهرست پرینترها با win32print و چاپ با GDI.

فقط روی ویندوز بارگذاری می‌شود (pywin32 لازم است).
"""

from __future__ import annotations

import threading
from typing import Iterable, Optional

from PIL import Image

from .platform_base import JobCanceled, PrintError, PrinterBackend, PrinterInfo, ProgressCallback

# وضعیت‌های PRINTER_INFO_2.Status
_PRINTER_STATUS_PAUSED = 0x00000001
_PRINTER_STATUS_ERROR = 0x00000002
_PRINTER_STATUS_PENDING_DELETION = 0x00000004
_PRINTER_STATUS_PAPER_JAM = 0x00000008
_PRINTER_STATUS_PAPER_OUT = 0x00000010
_PRINTER_STATUS_OFFLINE = 0x00000080
_PRINTER_STATUS_BUSY = 0x00000200
_PRINTER_STATUS_PRINTING = 0x00000400
_PRINTER_STATUS_IO_ACTIVE = 0x00001000
_PRINTER_STATUS_ERROR_BITS = (
    _PRINTER_STATUS_ERROR
    | _PRINTER_STATUS_PAPER_JAM
    | _PRINTER_STATUS_PAPER_OUT
    | _PRINTER_STATUS_PENDING_DELETION
)


class WindowsBackend(PrinterBackend):
    name = "windows"

    # ---------- فهرست پرینترها ----------

    def list_printers(self) -> list[PrinterInfo]:
        import win32print

        flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
        try:
            default = win32print.GetDefaultPrinter()
        except Exception:
            default = ""

        try:
            raw_list = win32print.EnumPrinters(flags, None, 2)
        except Exception:
            try:
                raw_list = win32print.EnumPrinters(flags)
            except Exception as exc:
                raise PrintError(f"خطا در خواندن پرینترها: {exc}") from exc

        result: list[PrinterInfo] = []
        for item in raw_list:
            name = self._item_name(item)
            if not name:
                continue
            status, status_text = self._printer_status(name)
            result.append(
                PrinterInfo(
                    name=name,
                    is_default=(name == default),
                    status=status,
                    status_text=status_text,
                )
            )
        return result

    @staticmethod
    def _item_name(item: object) -> str:
        """استخراج نام پرینتر از خروجی EnumPrinters.

        سطح ۲ → دیکشنری PRINTER_INFO_2 با کلید `pPrinterName`
        سطح ۱ → تاپل (flags, description, name, comment) با نام در ایندکس ۲
        """
        if isinstance(item, dict):
            for key in ("pPrinterName", "pName", "Name", "name"):
                value = item.get(key)
                if value:
                    return str(value)
            return ""
        if isinstance(item, (tuple, list)):
            if len(item) >= 4:
                return str(item[2] or "")
            if len(item) > 1:
                return str(item[1] or "")
            if len(item) == 1:
                return str(item[0] or "")
            return ""
        return str(item or "")

    def _printer_status(self, name: str) -> tuple[str, str]:
        import win32print

        handle = None
        try:
            handle = win32print.OpenPrinter(name)
            info = win32print.GetPrinter(handle, 2)
            st = int(info.get("Status", 0) or 0) if isinstance(info, dict) else 0
            cjobs = int(info.get("cJobs", 0) or 0) if isinstance(info, dict) else 0
        except Exception:
            return "ready", ""
        finally:
            if handle is not None:
                try:
                    win32print.ClosePrinter(handle)
                except Exception:
                    pass

        if st & _PRINTER_STATUS_OFFLINE:
            return "offline", "آفلاین"
        if st & _PRINTER_STATUS_ERROR_BITS:
            return "error", "خطا"
        if (st & (_PRINTER_STATUS_BUSY | _PRINTER_STATUS_PRINTING)) or cjobs > 0:
            return "busy", "مشغول"
        return "ready", ""

    # ---------- پرینترهای مجازی (خروجی فایل) ----------

    _MEDIA_SHORT_IN = (
        ("iso_a4", 8.27),
        ("iso_a5", 5.83),
        ("iso_a6", 4.13),
        ("na_letter", 8.5),
        ("na_legal", 8.5),
        ("na_index-4x6", 4.0),
    )

    @staticmethod
    def media_short_inches(media: Optional[str]) -> float:
        """کوتاه‌ترین ضلع کاغذ بر حسب اینچ بر اساس media IPP (پیش‌فرض A4)."""
        m = (media or "").strip().lower()
        for key, value in WindowsBackend._MEDIA_SHORT_IN:
            if m.startswith(key):
                return value
        return 8.27

    @staticmethod
    def _virtual_output_kind(printer_name: str) -> str:
        """خروجی: 'pdf' | 'unsupported' | '' — پرینترهایی که دیالوگ ذخیره باز می‌کنند."""
        import win32print

        handle = None
        try:
            handle = win32print.OpenPrinter(printer_name)
            info = win32print.GetPrinter(handle, 2)
        except Exception:
            return ""
        finally:
            if handle is not None:
                try:
                    win32print.ClosePrinter(handle)
                except Exception:
                    pass
        if not isinstance(info, dict):
            return ""
        port = str(info.get("pPortName") or "").upper()
        prompt = "PORTPROMPT" in port or port.rstrip(":") == "FILE"
        if not prompt:
            return ""
        haystack = f"{info.get('pDriverName') or ''} {printer_name}".lower()
        return "pdf" if "pdf" in haystack else "unsupported"

    @staticmethod
    def _save_as_pdf(
        printer_name: str,
        pages: Iterable[Image.Image],
        job_name: str,
        cancel_event: Optional[threading.Event],
        progress: Optional[ProgressCallback],
        media: Optional[str],
        copies: int,
        out_dir=None,
    ) -> None:
        """ذخیره‌ی مستقیم صفحات در فایل PDF (بدون دیالوگ و بدون GDI)."""
        import re
        import subprocess
        import tempfile
        import time as _time
        from pathlib import Path

        imgs: list[Image.Image] = []
        for page in pages:
            if cancel_event is not None and cancel_event.is_set():
                raise JobCanceled()
            imgs.append(page.convert("RGB"))
        if not imgs:
            raise PrintError("سند صفحه‌ای برای چاپ ندارد")
        if copies > 1:
            imgs = imgs * max(1, copies)

        target = Path(out_dir) if out_dir else Path.home() / "printbridge-output"
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError:
            target = Path(tempfile.gettempdir()) / "printbridge-output"
            target.mkdir(parents=True, exist_ok=True)

        # برچسب dpi از ابعاد پیکسل و اندازه‌ی کاغذ تا اندازه‌ی واقعی درست بماند
        w, h = imgs[0].size
        dpi = min(w, h) / WindowsBackend.media_short_inches(media)
        dpi = max(36.0, min(1200.0, dpi))

        safe = re.sub(r'[\\/:*?"<>|]+', "_", job_name or printer_name or "document")
        safe = safe.strip()[:80] or "document"
        path = target / f"{safe}-{_time.time_ns()}.pdf"
        try:
            imgs[0].save(
                path,
                "PDF",
                save_all=True,
                append_images=imgs[1:],
                resolution=dpi,
            )
        except Exception as exc:
            raise PrintError(f"ذخیره فایل PDF ناموفق بود: {exc}") from exc
        if progress:
            progress(len(imgs), len(imgs))
        # نمایش فایل در اکسپلورر تا کاربر خروجی را ببیند
        try:
            subprocess.Popen(["explorer", "/select,", str(path)])
        except Exception:
            pass

    # ---------- چاپ ----------

    def print_pages(
        self,
        printer_name: str,
        pages: Iterable[Image.Image],
        job_name: str,
        cancel_event: Optional[threading.Event],
        progress: Optional[ProgressCallback] = None,
        media: Optional[str] = None,
        copies: int = 1,
    ) -> None:
        # پرینترهای مجازی با پورت PORTPROMPT/FILE (مثل Microsoft Print to PDF):
        # به‌جای دیالوگ ذخیره، خروجی را خودمان در فایل PDF می‌نویسیم
        kind = self._virtual_output_kind(printer_name)
        if kind == "pdf":
            self._save_as_pdf(
                printer_name, pages, job_name, cancel_event, progress, media, copies
            )
            return
        if kind == "unsupported":
            raise PrintError(
                f"پرینتر «{printer_name}» خروجی فایل دارد و پشتیبانی نمی‌شود؛ "
                "یک پرینتر PDF یا پرینتر واقعی انتخاب کنید"
            )

        import win32con
        import win32ui

        self._log_line(
            f"START printer={printer_name} job={job_name!r} copies={copies} "
            f"media={media!r} fmt={getattr(self, '_last_fmt', '')!r}"
        )
        hDC = win32ui.CreateDC()
        created = False
        try:
            created = self._create_printer_dc(hDC, printer_name)
            if not created:
                raise PrintError(f"ایجاد اتصال به پرینتر «{printer_name}» ناموفق بود")
        except PrintError:
            raise
        except Exception as exc:
            raise PrintError(f"پرینتر در دسترس نیست: {exc}") from exc

        doc_started = False
        aborted = False
        try:
            try:
                hDC.StartDoc(job_name)
            except Exception:
                hDC.StartDoc((job_name, None))
            doc_started = True

            # اطمینان از واحد پیکسلی (بعضی درایورها حالت دیگری می‌گذارند)
            try:
                before_mm = hDC.GetMapMode()
                hDC.SetMapMode(win32con.MM_TEXT)
                hDC.SetWindowOrg((0, 0))
                hDC.SetViewportOrg((0, 0))
                self._log_line(f"MAPMODE {before_mm}->{hDC.GetMapMode()}")
            except Exception as exc:  # noqa: BLE001
                self._log_line(f"MAPMODE error={exc}")

            # ناحیه‌ی چاپ‌پذیر (پیکسل)
            try:
                horz = hDC.GetDeviceCaps(win32con.HORZRES)
                vert = hDC.GetDeviceCaps(win32con.VERTRES)
                logdpi = hDC.GetDeviceCaps(win32con.LOGPIXELSX)
                bits = hDC.GetDeviceCaps(win32con.BITSPIXEL)
            except Exception:
                horz = vert = logdpi = bits = 0
            if horz <= 0 or vert <= 0:
                horz, vert = 2480, 3508  # تقریب A4 در ۳۰۰dpi
            self._log_line(
                f"CAPS horz={horz} vert={vert} logdpi={logdpi} bits={bits}"
            )

            margin = max(4, int(min(horz, vert) * 0.01))
            area_w = horz - 2 * margin
            area_h = vert - 2 * margin

            printed = 0
            for page in pages:
                for _copy in range(max(1, copies)):
                    if cancel_event is not None and cancel_event.is_set():
                        raise JobCanceled()
                    hDC.StartPage()
                    try:
                        self._draw_image(hDC, page, area_w, area_h, margin)
                    finally:
                        hDC.EndPage()
                    printed += 1
                    if progress:
                        progress(printed, printed)
            if printed == 0:
                raise PrintError("سند صفحه‌ای برای چاپ ندارد")
            self._log_line(f"DONE pages={printed}")
        except JobCanceled:
            aborted = True
            try:
                hDC.AbortDoc()
            except Exception:
                pass
            self._log_line("CANCELED")
            raise
        except PrintError:
            aborted = True
            try:
                hDC.AbortDoc()
            except Exception:
                pass
            self._log_line("ERROR (PrintError)")
            raise
        except Exception as exc:
            aborted = True
            try:
                hDC.AbortDoc()
            except Exception:
                pass
            self._log_line(f"ERROR {exc!r}")
            raise PrintError(f"خطا هنگام چاپ: {exc}") from exc
        finally:
            if doc_started and not aborted:
                try:
                    hDC.EndDoc()
                except Exception:
                    pass
            try:
                hDC.DeleteDC()
            except Exception:
                pass

    @staticmethod
    def _log_line(text: str) -> None:
        """لاگ تشخیصی چاپ — %TEMP%\\printbridge-print.log (برای پشتیبانی)."""
        import datetime
        import tempfile
        from pathlib import Path

        try:
            path = Path(tempfile.gettempdir()) / "printbridge-print.log"
            try:
                if path.exists() and path.stat().st_size > 2_000_000:
                    path.write_text("", encoding="utf-8")
            except OSError:
                pass
            stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(f"[{stamp}] {text}\n")
        except Exception:  # noqa: BLE001
            pass

    def print_test_page(
        self, printer_name: str, output_file: Optional[str] = None
    ) -> str:
        """چاپ صفحه‌ی آزمایشی: کادر+متن برداری GDI و تصویر رستر + لاگ تشخیصی.

        خروجی: مسیر فایل لاگ برای ارسال به پشتیبانی.
        """
        import win32con
        import win32ui
        from PIL import Image, ImageDraw

        from .render import find_font

        parts = [f"TESTPAGE printer={printer_name} output={output_file or 'spool'}"]
        hDC = win32ui.CreateDC()
        try:
            self._create_printer_dc(hDC, printer_name)
            caps = {}
            try:
                caps = {
                    "horz": hDC.GetDeviceCaps(win32con.HORZRES),
                    "vert": hDC.GetDeviceCaps(win32con.VERTRES),
                    "logdpi": hDC.GetDeviceCaps(win32con.LOGPIXELSX),
                    "bits": hDC.GetDeviceCaps(win32con.BITSPIXEL),
                }
            except Exception as exc:  # noqa: BLE001
                caps = {"caps_error": str(exc)}
            parts.append(f"caps={caps}")
            try:
                before_mm = hDC.GetMapMode()
                hDC.SetMapMode(win32con.MM_TEXT)
                hDC.SetWindowOrg((0, 0))
                hDC.SetViewportOrg((0, 0))
                parts.append(f"mapmode {before_mm}->{hDC.GetMapMode()}")
            except Exception as exc:  # noqa: BLE001
                parts.append(f"mapmode_error={exc}")

            if output_file:
                hDC.StartDoc("PrintBridge test page", output_file)
            else:
                hDC.StartDoc("PrintBridge test page")
            try:
                horz = int(caps.get("horz") or 0)
                vert = int(caps.get("vert") or 0)
                if horz <= 0 or vert <= 0:
                    horz, vert = 2480, 3508
                hDC.StartPage()
                try:
                    # ۱) کادر برداری با قلم کلفت (اگر چاپ شد، GDI برداری کار می‌کند)
                    mx = max(20, horz // 30)
                    my = max(20, vert // 30)
                    pen_w = max(24, horz // 80)
                    try:
                        pen = win32ui.CreatePen(win32con.PS_SOLID, pen_w, 0x000000)
                        brush = win32ui.CreateBrush()  # براش خالی
                        brush.CreateSolidBrush(0xFFFFFF)
                        old_pen = hDC.SelectObject(pen)
                        old_brush = hDC.SelectObject(brush)
                        try:
                            hDC.Rectangle((mx, my, horz - mx, vert - my))
                        finally:
                            if old_pen is not None:
                                hDC.SelectObject(old_pen)
                            if old_brush is not None:
                                hDC.SelectObject(old_brush)
                        parts.append("vector_rectangle=ok")
                    except Exception as exc:  # noqa: BLE001
                        parts.append(f"vector_rectangle=ERR {exc}")

                    # ۲) متن برداری واقعی GDI (ASCII — بدون نیاز به شکل‌دهی)
                    try:
                        hDC.SetTextColor(0x000000)
                        hDC.TextOut(
                            mx + pen_w + 12,
                            my + pen_w + 12,
                            "PrintBridge TEST PAGE - vector text OK",
                        )
                        parts.append("vector_text=ok")
                    except Exception as exc:  # noqa: BLE001
                        parts.append(f"vector_text=ERR {exc}")

                    # ۳) تصویر رستر — دقیقاً همان مسیر چاپ عادی
                    try:
                        label = Image.new("RGB", (900, 520), (215, 25, 25))
                        d = ImageDraw.Draw(label)
                        try:
                            font = find_font(56)
                            txt = "چاپ آزمایشی پرینت‌بریج"
                            tw = d.textlength(txt, font=font)
                            d.text(((900 - tw) / 2, 210), txt, font=font, fill="white")
                        except Exception:  # noqa: BLE001
                            pass
                        aw = int(horz * 0.7)
                        ah = int(vert * 0.7)
                        self._draw_image(hDC, label, aw, ah, (horz - aw) // 2)
                        parts.append("raster_image=ok")
                    except Exception as exc:  # noqa: BLE001
                        parts.append(f"raster_image=ERR {exc}")

                    # ۴) خواندن برگشتی پیکسل (بعضی درایورها پشتیبانی نمی‌کنند)
                    try:
                        c = hDC.GetPixel(horz // 2, vert // 2)
                        parts.append(f"readback_center=0x{c & 0xFFFFFFFF:08X}")
                    except Exception as exc:  # noqa: BLE001
                        parts.append(f"readback_center=ERR {exc}")
                finally:
                    hDC.EndPage()
            finally:
                hDC.EndDoc()
        finally:
            hDC.DeleteDC()

        self._log_line(" | ".join(parts))
        import tempfile
        from pathlib import Path

        return str(Path(tempfile.gettempdir()) / "printbridge-print.log")

    @staticmethod
    def _create_printer_dc(hDC, printer_name: str) -> bool:
        """ساخت DC پرینتر — در pywin32 متد CreateDC نیست؛ CreatePrinterDC درست است."""
        try:
            hDC.CreatePrinterDC(printer_name)
            return True
        except Exception as exc:  # noqa: BLE001
            raise PrintError(str(exc)) from exc

    @staticmethod
    def _stretch_dibits(hDC, img: Image.Image, x: int, y: int,
                        dst_w: int, dst_h: int) -> int:
        """فراخوانی مستقیم gdi32.StretchDIBits با ctypes.

        استانداردترین روش ترسیم تصویر روی پرینتر: GDI خودش تبدیل DIB
        (۳۲بیت) به فرمت دستگاه (۸بیت/تک‌رنک/...) را انجام می‌دهد.
        pywin32 این متد را ارائه نمی‌دهد؛ با ctypes از DLL صدا می‌زنیم.
        """
        import ctypes
        from ctypes import wintypes

        src_w, src_h = img.size
        # BGRX کم‌اهمیت (X) — ترتیب استاندارد DIB ویندوز
        bits = img.tobytes("raw", "BGRX")
        buf = ctypes.create_string_buffer(bits, len(bits))

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", ctypes.c_long),
                ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [
                ("bmiHeader", BITMAPINFOHEADER),
                ("bmiColors", wintypes.DWORD * 4),
            ]

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = src_w
        bmi.bmiHeader.biHeight = -src_h  # بالا-به-پایین
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        bmi.bmiHeader.biSizeImage = src_w * src_h * 4

        gdi32 = ctypes.windll.gdi32
        fn = gdi32.StretchDIBits
        fn.argtypes = [
            ctypes.c_void_p,  # HDC
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,  # x, y, cx, cy
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,  # src rect
            ctypes.c_void_p,  # lpvBits
            ctypes.c_void_p,  # lpbmi
            wintypes.UINT,    # iUsage
            wintypes.DWORD,   # rop
        ]
        fn.restype = ctypes.c_int
        return int(
            fn(
                hDC.GetSafeHdc(),
                x, y, dst_w, dst_h,
                0, 0, src_w, src_h,
                buf, ctypes.byref(bmi),
                0,           # DIB_RGB_COLORS
                0x00CC0020,  # SRCCOPY
            )
        )

    @staticmethod
    def _verify_draw(hDC, img: Image.Image, x: int, y: int,
                     dst_w: int, dst_h: int) -> str:
        """«match» = جای جوهر نشسته؛ «mismatch» = سفید مانده؛ «unknown» = ناخوانا."""
        src_w, src_h = img.size
        checked = matched = 0
        for fx in (0.2, 0.35, 0.5, 0.65, 0.8):
            for fy in (0.2, 0.35, 0.5, 0.65, 0.8):
                sx = int(src_w * fx)
                sy = int(src_h * fy)
                try:
                    exp = img.getpixel((sx, sy))
                except Exception:  # noqa: BLE001
                    continue
                if sum(exp) > 600:  # پیکسل روشنِ منبع قابل استفاده نیست
                    continue
                dx = x + int((sx + 0.5) * dst_w / src_w)
                dy = y + int((sy + 0.5) * dst_h / src_h)
                try:
                    act = hDC.GetPixel(dx, dy)
                except Exception:  # noqa: BLE001
                    return "unknown"
                if act in (-1, 0xFFFFFFFF):  # CLR_INVALID
                    return "unknown"
                act_rgb = (act & 0xFF, (act >> 8) & 0xFF, (act >> 16) & 0xFF)
                checked += 1
                if sum(act_rgb) <= 690:  # غیرسفید = جوهر نشسته
                    matched += 1
        if checked == 0:
            return "unknown"
        return "match" if matched > 0 else "mismatch"

    @staticmethod
    def _draw_image(hDC, img: Image.Image, area_w: int, area_h: int,
                    margin: int) -> None:
        """تصویر را با حفظ نسبت ابعاد در ناحیه‌ی چاپ می‌کشد.

        مسیر اصلی: StretchDIBits مستقیم gdi32 (روی پرینترهای ۸ بیت/تک‌رنک
        مانند HP LaserJetهای قدیمی هم کار می‌کند — علت چاپ سفید). اگر ننشست،
        با پشتیبان‌ها ادامه می‌دهیم و در نهایت خطا می‌دهیم به‌جای چاپ سفید.
        """
        import io

        import win32con
        import win32gui
        import win32ui

        img = img.convert("RGB")
        src_w, src_h = img.size
        if src_w <= 0 or src_h <= 0:
            return

        scale = min(area_w / src_w, area_h / src_h)
        dst_w = max(1, int(src_w * scale))
        dst_h = max(1, int(src_h * scale))
        x = margin + (area_w - dst_w) // 2
        y = margin + (area_h - dst_h) // 2
        rect = f"({x},{y},{dst_w}x{dst_h})"

        try:
            hDC.RealizePalette()
        except Exception:  # noqa: BLE001
            pass

        def insurance_paint() -> None:
            """ترسیم دوم با Paint (بیمه — محتوا یکسان، بی‌اثر نیست)."""
            try:
                b = win32ui.CreateBitmap()
                b.LoadPPMFile(io.BytesIO(img.tobytes("raw", "RGB")), (src_w, src_h))
                try:
                    b.Paint(
                        hDC,
                        (x, y, x + dst_w, y + dst_h),
                        (0, 0, src_w, src_h),
                        win32con.SRCCOPY,
                    )
                finally:
                    try:
                        win32gui.DeleteObject(b.GetHandle())
                    except Exception:  # noqa: BLE001
                        pass
            except Exception:  # noqa: BLE001
                pass

        # ---------- مسیر اصلی: StretchDIBits ----------
        try:
            ret = WindowsBackend._stretch_dibits(hDC, img, x, y, dst_w, dst_h)
            WindowsBackend._log_line(f"STRETCHDIBITS ret={ret} rect={rect}")
            if ret != 0:
                # ملاک موفقیت، ret>0 از قرارداد StretchDIBits است. خواندن
                # پیکسل روی بعضی درایورها (HP) حین ضبط EMF همیشه سفید برمی
                # گرداند و باعث خطای کاذب می‌شد — فقط برای لاگ استفاده می‌شود
                verdict = WindowsBackend._verify_draw(hDC, img, x, y, dst_w, dst_h)
                insurance_paint()
                note = " (readback-unreliable)" if verdict == "mismatch" else ""
                WindowsBackend._log_line(
                    f"DRAW method=stretchdibits verdict={verdict}{note} rect={rect}"
                )
                return
            WindowsBackend._log_line(f"STRETCHDIBITS ret=0 → fallback")
        except Exception as exc:  # noqa: BLE001
            WindowsBackend._log_line(f"STRETCHDIBITS ERR {exc!r} rect={rect}")

        # ---------- پشتیبان‌ها: StretchBlt سپس Paint ----------
        drawn = False
        method = "?"
        bmp = win32ui.CreateBitmap()
        bmp.LoadPPMFile(io.BytesIO(img.tobytes("raw", "RGB")), (src_w, src_h))
        src_dc = hDC.CreateCompatibleDC()  # بدون آرگومان → سازگار با صفحه
        try:
            try:
                win32gui.SetStretchBltMode(hDC.GetSafeHdc(), win32con.COLORONCOLOR)
            except Exception:  # noqa: BLE001
                pass
            old = src_dc.SelectObject(bmp)
            try:
                hDC.StretchBlt(
                    (x, y), (dst_w, dst_h),
                    src_dc,
                    (0, 0), (src_w, src_h),
                    win32con.SRCCOPY,
                )
                drawn = True
                method = "stretchblt"
            finally:
                if old is not None:
                    src_dc.SelectObject(old)
        except Exception as exc:  # noqa: BLE001
            WindowsBackend._log_line(f"STRETCHBLT ERR {exc!r}")
            try:
                bmp.Paint(
                    hDC,
                    (x, y, x + dst_w, y + dst_h),
                    (0, 0, src_w, src_h),
                    win32con.SRCCOPY,
                )
                drawn = True
                method = "paint-fallback"
            except Exception as exc2:  # noqa: BLE001
                WindowsBackend._log_line(f"PAINT ERR {exc2!r}")
                raise PrintError(
                    f"کشیدن تصویر روی پرینتر ناموفق بود: {exc2}"
                ) from exc2
        finally:
            try:
                src_dc.DeleteDC()
            except Exception:  # noqa: BLE001
                pass
            try:
                win32gui.DeleteObject(bmp.GetHandle())
            except Exception:  # noqa: BLE001
                pass
        if not drawn:
            raise PrintError("کشیدن تصویر روی پرینتر ناموفق بود")

        insurance_paint()

        verdict = WindowsBackend._verify_draw(hDC, img, x, y, dst_w, dst_h)
        note = " (readback-unreliable)" if verdict == "mismatch" else ""
        WindowsBackend._log_line(
            f"DRAW method={method}+insurance verdict={verdict}{note} rect={rect}"
        )
        # mismatch دیگر خطا نمی‌دهد: خواندن پیکسل حین ضبط EMF قابل‌اعتماد
        # نیست (شواهد میدانی: نوسان unknown/mismatch روی یک پرینتر در حالی
        # که چاپ واقعی درست بود) — اینجا فقط مسیر واقعاً شکست‌خورده بالا می‌آید
