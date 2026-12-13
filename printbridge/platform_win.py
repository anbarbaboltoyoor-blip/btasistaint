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
        import win32con
        import win32ui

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
        stretch_style = None  # تشخیص امضای درست StretchDIBits
        try:
            try:
                hDC.StartDoc(job_name)
            except Exception:
                hDC.StartDoc((job_name, None))
            doc_started = True

            try:
                hDC.SetStretchBltMode(win32con.HALFTONE)
            except Exception:
                pass

            # ناحیه‌ی چاپ‌پذیر (پیکسل)
            try:
                horz = hDC.GetDeviceCaps(win32con.HORZRES)
                vert = hDC.GetDeviceCaps(win32con.VERTRES)
            except Exception:
                horz = vert = 0
            if horz <= 0 or vert <= 0:
                horz, vert = 2480, 3508  # تقریب A4 در ۳۰۰dpi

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
                        stretch_style = self._draw_image(
                            hDC, page, area_w, area_h, margin, stretch_style
                        )
                    finally:
                        hDC.EndPage()
                    printed += 1
                    if progress:
                        progress(printed, printed)
            if printed == 0:
                raise PrintError("سند صفحه‌ای برای چاپ ندارد")
        except JobCanceled:
            aborted = True
            try:
                hDC.AbortDoc()
            except Exception:
                pass
            raise
        except PrintError:
            aborted = True
            try:
                hDC.AbortDoc()
            except Exception:
                pass
            raise
        except Exception as exc:
            aborted = True
            try:
                hDC.AbortDoc()
            except Exception:
                pass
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
    def _create_printer_dc(hDC, printer_name: str) -> bool:
        """ساخت DC پرینتر با چند امکان امضای pywin32."""
        attempts = (
            ("Win32", printer_name, None),
            (None, printer_name, None),
        )
        last_exc: Optional[Exception] = None
        for args in attempts:
            try:
                hDC.CreateDC(*args)
                return True
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
        try:
            hDC.CreateDC(printer_name)
            return True
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
        if last_exc:
            raise PrintError(str(last_exc))
        return False

    @staticmethod
    def _draw_image(hDC, img: Image.Image, area_w: int, area_h: int,
                    margin: int, style) -> object:
        """تصویر را با حفظ نسبت ابعاد در ناحیه‌ی چاپ می‌کشد."""
        import struct

        import win32con

        img = img.convert("RGB")
        src_w, src_h = img.size
        if src_w <= 0 or src_h <= 0:
            return style

        scale = min(area_w / src_w, area_h / src_h)
        dst_w = max(1, int(src_w * scale))
        dst_h = max(1, int(src_h * scale))
        x = margin + (area_w - dst_w) // 2
        y = margin + (area_h - dst_h) // 2

        bits = img.tobytes("raw", "BGRX")
        # BITMAPINFOHEADER با ارتفاع منفی (top-down)
        bmi = struct.pack(
            "<IiiHHIIiiII",
            40, src_w, -src_h, 1, 32, 0, 0, 0, 0, 0, 0,
        )

        if style in (12, None):
            try:
                hDC.StretchDIBits(
                    x, y, dst_w, dst_h,
                    0, 0, src_w, src_h,
                    bits, bmi, win32con.DIB_RGB_COLORS, win32con.SRCCOPY,
                )
                return 12
            except TypeError:
                pass
            except Exception:
                pass
        try:
            hDC.StretchDIBits(
                x, y, dst_w, dst_h,
                0, 0, src_w, src_h,
                bits, bmi, win32con.SRCCOPY,
            )
            return 11
        except Exception as exc:
            raise PrintError(f"کشیدن تصویر روی پرینتر ناموفق بود: {exc}") from exc
