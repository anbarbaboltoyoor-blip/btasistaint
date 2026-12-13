"""قرارداد مشترک بین پیاده‌سازی‌های چاپ (ویندوز / توسعه)."""

from __future__ import annotations

import abc
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from PIL import Image

# پیشرفت چاپ: (شماره‌ی صفحه‌ی در حال چاپ (۱‌به‌بالا)، کل صفحات)
ProgressCallback = Callable[[int, int], None]


@dataclass
class PrinterInfo:
    name: str
    is_default: bool = False
    status: str = "ready"  # ready | busy | offline | error
    status_text: str = ""

    @property
    def ok(self) -> bool:
        return self.status in ("ready", "busy")


class PrinterBackend(abc.ABC):
    """چاپ را روی سیستم‌عامل میزبان انجام می‌دهد."""

    name = "base"

    @abc.abstractmethod
    def list_printers(self) -> list[PrinterInfo]:
        """فهرست پرینترهای نصب‌شده."""

    @abc.abstractmethod
    def print_pages(
        self,
        printer_name: str,
        pages: Iterable[Image.Image],
        job_name: str,
        cancel_event,
        progress: Optional[ProgressCallback] = None,
        media: Optional[str] = None,
        copies: int = 1,
    ) -> None:
        """صفحات (تصویر) را با پرینتر داده‌شده چاپ می‌کند.

        `copies` تعداد نسخه‌ی هر صفحه است. در صورت تنظیم `cancel_event`
        باید بین صفحات به آن سر بزند و `JobCanceled` پرتاب کند.
        """

    def close(self) -> None:  # noqa: B027
        pass


class PrintError(Exception):
    """خطای عمومی چاپ."""


class JobCanceled(PrintError):
    """کار لغو شده است."""
