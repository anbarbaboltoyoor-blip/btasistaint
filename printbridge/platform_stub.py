"""پیاده‌سازی توسعه/آزمون: به‌جای چاپ واقعی، صفحات را در پوشه ذخیره می‌کند.

فقط برای سیستم‌عامل‌های غیر ویندوز (توسعه و تست) استفاده می‌شود.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Iterable, Optional

from PIL import Image

from .platform_base import JobCanceled, PrinterBackend, PrinterInfo, ProgressCallback


class StubBackend(PrinterBackend):
    name = "stub"

    def __init__(self, output_dir: str | Path | None = None):
        self.output_dir = Path(
            output_dir or Path.home() / "printbridge-output"
        ).expanduser()
        # پرینترهای ساختگی برای تست رابط کاربری
        self.fake_printers = [
            PrinterInfo(name="PDF-Writer (ساختگی)", is_default=True, status="ready"),
            PrinterInfo(name="Label-Printer (ساختگی)", is_default=False, status="ready"),
            PrinterInfo(name="Old-Laser (ساختگی)", is_default=False, status="offline",
                        status_text="آفلاین"),
        ]

    def list_printers(self) -> list[PrinterInfo]:
        return list(self.fake_printers)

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
        self.output_dir.mkdir(parents=True, exist_ok=True)
        safe_job = "".join(c if c.isalnum() or c in "-_ " else "_" for c in job_name)
        unique = f"{int(time.time())}_{time.time_ns() % 1_000_000:06d}"
        job_dir = self.output_dir / f"{unique}_{safe_job[:40]}"
        job_dir.mkdir(parents=True, exist_ok=True)
        copies = max(1, int(copies or 1))
        total = 0
        for page in pages:
            for _copy in range(copies):
                if cancel_event is not None and cancel_event.is_set():
                    raise JobCanceled()
                total += 1
                page.save(job_dir / f"page-{total:03d}.png")
                if progress:
                    progress(total, total)
        (job_dir / "printer.txt").write_text(
            f"printer: {printer_name}\nmedia: {media}\ncopies: {copies}\npages: {total}\n",
            encoding="utf-8",
        )
        # کمی مکث تا وضعیت «در حال چاپ» در رابط دیده شود
        time.sleep(0.2)
