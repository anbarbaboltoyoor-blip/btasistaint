"""پنجره‌ی ویندوزی پرینت‌بریج (tkinter، فارسی)."""

from __future__ import annotations

import sys
import threading
from typing import Optional

import tkinter as tk
from tkinter import messagebox, ttk

from . import APP_NAME_FA, __version__

# ---------- متن فارسی برای Tk ----------

_reshaper = None
_bidi = None
try:
    import arabic_reshaper as _reshaper
    from bidi.algorithm import get_display as _bidi
except Exception:  # noqa: BLE001
    pass


def fa(text: str) -> str:
    """شکل‌دهی متن عربی/فارسی برای نمایش در Tk."""
    if not text:
        return text
    try:
        if _reshaper is not None and _bidi is not None:
            return _bidi(_reshaper.reshape(text))
    except Exception:  # noqa: BLE001
        pass
    return text


class Gui:
    def __init__(self, app, start_in_tray: bool = False):
        self.app = app
        self.root = tk.Tk()
        self.root.title(f"{APP_NAME_FA} — اشتراک پرینتر در شبکه")
        self.root.geometry("760x700")
        self.root.minsize(660, 620)
        self._qr_photo = None
        self._last_urls: list[str] = []
        self._printer_names: list[str] = []
        self._tick_count = 0
        self._start_in_tray = bool(start_in_tray)
        self._tray_icon = None
        # صف callbackها: نتیجه‌ی کارهای پس‌زمینه در نخ اصلی اجرا می‌شود
        self._pending: list = []
        self._pending_lock = threading.Lock()
        self._build()
        self._tick()

    def _run_async(self, fn, on_done=None):
        """اجرای کار سنگین در نخ جدا؛ نتیجه در نخ اصلی تحویل داده می‌شود."""

        def worker():
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001
                result = exc
            if on_done is not None:
                with self._pending_lock:
                    self._pending.append((on_done, result))

        threading.Thread(target=worker, daemon=True).start()

    def _drain_pending(self) -> None:
        with self._pending_lock:
            pending, self._pending = self._pending, []
        for on_done, result in pending:
            try:
                on_done(result)
            except Exception:  # noqa: BLE001
                pass

    # ---------- ساخت رابط ----------

    def _build(self) -> None:
        root = self.root

        style = ttk.Style(root)
        try:
            style.theme_use("clam")
        except Exception:  # noqa: BLE001
            pass

        # هدر
        header = tk.Frame(root, bg="#1d4ed8", padx=12, pady=10)
        header.pack(fill="x")
        tk.Label(
            header, text=fa(APP_NAME_FA), bg="#1d4ed8", fg="white",
            font=("Segoe UI", 16, "bold"),
        ).pack(anchor="e")
        tk.Label(
            header,
            text=fa("اشتراک پرینترهای این کامپیوتر برای گوشی و تبلت"),
            bg="#1d4ed8", fg="#dbeafe", font=("Segoe UI", 9),
        ).pack(anchor="e")

        # بدنه
        body = tk.Frame(root, padx=10, pady=8)
        body.pack(fill="both", expand=True)

        # --- وضعیت سرور ---
        status_card = tk.LabelFrame(
            body, text=fa(" وضعیت سرور "), padx=10, pady=8, font=("Segoe UI", 10, "bold")
        )
        status_card.pack(fill="x", pady=(0, 8))

        row1 = tk.Frame(status_card)
        row1.pack(fill="x")
        self.status_dot = tk.Label(row1, text="●", fg="#94a3b8", font=("Segoe UI", 14))
        self.status_dot.pack(side="right", padx=(6, 0))
        self.status_label = tk.Label(
            row1, text=fa("در حال راه‌اندازی…"), anchor="e",
            font=("Segoe UI", 10, "bold"),
        )
        self.status_label.pack(side="right", fill="x", expand=True)

        self.jobs_label = tk.Label(
            status_card, text="", anchor="e", fg="#475569", font=("Segoe UI", 9)
        )
        self.jobs_label.pack(fill="x")

        # آدرس‌ها + QR
        info_row = tk.Frame(status_card)
        info_row.pack(fill="x", pady=(6, 0))
        self.url_frame = tk.Frame(info_row)
        self.url_frame.pack(side="right", fill="x", expand=True)
        self.qr_label = tk.Label(info_row, text="", bd=1, relief="solid")
        self.qr_label.pack(side="left", padx=(0, 8))

        # --- پرینترها ---
        printers_card = tk.LabelFrame(
            body, text=fa(" پرینترهای نصب‌شده (برای مقصد چاپ اندروید انتخاب کنید) "),
            padx=8, pady=6, font=("Segoe UI", 10, "bold"),
        )
        printers_card.pack(fill="both", expand=True, pady=(0, 8))

        columns = ("name", "status")
        self.tree = ttk.Treeview(
            printers_card, columns=columns, show="headings", height=6, selectmode="browse"
        )
        self.tree.heading("name", text=fa("نام پرینتر"))
        self.tree.heading("status", text=fa("وضعیت"))
        self.tree.column("name", width=360, anchor="e")
        self.tree.column("status", width=110, anchor="center")
        vsb = ttk.Scrollbar(printers_card, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="right", fill="both", expand=True)
        vsb.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_printer_select)

        self.target_label = tk.Label(
            body, text="", anchor="e", fg="#1d4ed8", font=("Segoe UI", 9, "bold")
        )
        self.target_label.pack(fill="x", pady=(0, 8))

        # --- دکمه‌ها ---
        btn_row = tk.Frame(body)
        btn_row.pack(fill="x", pady=(0, 8))

        self.toggle_btn = tk.Button(
            btn_row, text=fa("شروع اشتراک"), width=16, bg="#1d4ed8", fg="white",
            font=("Segoe UI", 10, "bold"), relief="flat", padx=8, pady=4,
            command=self._on_toggle,
        )
        self.toggle_btn.pack(side="right", padx=(0, 6))

        tk.Button(
            btn_row, text=fa("باز کردن صفحه وب"), width=18, relief="flat",
            padx=8, pady=4, command=self._on_open_web,
        ).pack(side="right", padx=(0, 6))
        tk.Button(
            btn_row, text=fa("تازه‌سازی"), width=10, relief="flat",
            padx=8, pady=4, command=self._refresh_printers,
        ).pack(side="right")
        tk.Button(
            btn_row, text=fa("چاپ آزمایشی"), width=13, relief="flat",
            padx=8, pady=4, command=self._on_test_print,
        ).pack(side="right", padx=(0, 6))

        # --- تنظیمات ---
        settings = tk.LabelFrame(
            body, text=fa(" تنظیمات "), padx=10, pady=6, font=("Segoe UI", 10, "bold")
        )
        settings.pack(fill="x", pady=(0, 8))

        opts = tk.Frame(settings)
        opts.pack(fill="x")
        self.mdns_var = tk.BooleanVar(value=self.app.config.mdns_enabled)
        tk.Checkbutton(
            opts, text=fa("کشف خودکار در اندروید (mDNS)"), variable=self.mdns_var,
            anchor="e", command=self._on_mdns_toggle,
        ).pack(side="right")

        self.autostart_var = tk.BooleanVar(value=self.app.config.autostart_server)
        tk.Checkbutton(
            opts, text=fa("شروع خودکار هنگام اجرای برنامه"), variable=self.autostart_var,
            anchor="e", command=self._on_autostart_toggle,
        ).pack(side="right", padx=(0, 16))

        if sys.platform == "win32":
            self.winboot_var = tk.BooleanVar(value=self.app.config.run_with_windows)
            tk.Checkbutton(
                opts, text=fa("اجرا هنگام ورود به ویندوز"),
                variable=self.winboot_var, anchor="e",
                command=self._on_winboot_toggle,
            ).pack(side="right", padx=(0, 16))

            tray_row = tk.Frame(settings)
            tray_row.pack(fill="x", pady=(4, 0))
            self.tray_var = tk.BooleanVar(
                value=self._start_in_tray or self.app.config.tray_mode
            )
            tk.Checkbutton(
                tray_row,
                text=fa("کوچک‌شدن به نوای تسک هنگام بستن پنجره (اجرا در پس‌زمینه)"),
                variable=self.tray_var, anchor="e",
                command=self._on_tray_toggle,
            ).pack(side="right")

        port_row = tk.Frame(settings)
        port_row.pack(fill="x", pady=(4, 0))
        tk.Label(port_row, text=fa("پورت:"), anchor="e").pack(side="right")
        self.port_var = tk.StringVar(value=str(self.app.config.web_port))
        tk.Spinbox(
            port_row, from_=1024, to=65535, textvariable=self.port_var, width=6
        ).pack(side="right", padx=(4, 8))
        tk.Button(
            port_row, text=fa("اعمال (نیاز به راه‌اندازی مجدد)"),
            relief="flat", command=self._on_apply_port,
        ).pack(side="right", padx=(0, 8))

        # --- پیام‌ها ---
        self.log_label = tk.Label(
            body, text="", anchor="e", fg="#64748b", font=("Segoe UI", 9),
            wraplength=560, justify="right",
        )
        self.log_label.pack(fill="x")

        # پرینتر پیش‌فرض به‌عنوان مقصد انتخابی
        self._refresh_printers()

    # ---------- رخدادها ----------

    def _log(self, text: str) -> None:
        self.log_label.config(text=fa(text))

    def _on_toggle(self) -> None:
        if self.app.running:
            self._run_async(self.app.stop, on_done=lambda _: self.root.after(0, self._after_toggle_off))
        else:
            self.toggle_btn.config(state="disabled", text=fa("در حال شروع…"))

            def go():
                return self.app.start()

            def done(result):
                def apply():
                    self.toggle_btn.config(state="normal")
                    if result is True:
                        self._log("اشتراک‌گذاری آغاز شد.")
                    else:
                        self._log(self.app.last_error or "شروع ناموفق بود.")
                        messagebox.showerror(
                            f"{APP_NAME_FA}",
                            self.app.last_error or "شروع سرور ناموفق بود.",
                            parent=self.root,
                        )
                    self._update_status()

                self.root.after(0, apply)

            self._run_async(go, on_done=done)

    def _after_toggle_off(self) -> None:
        self.toggle_btn.config(state="normal", text=fa("شروع اشتراک"))
        self._log("اشتراک‌گذاری متوقف شد.")
        self._update_status()

    def _on_open_web(self) -> None:
        if not self.app.running:
            messagebox.showinfo(
                f"{APP_NAME_FA}",
                fa("اول «شروع اشتراک» را بزنید."),
                parent=self.root,
            )
            return
        self.app.open_web()

    def _on_test_print(self) -> None:
        """چاپ صفحه‌ی آزمایشی (کادر+متن برداری + تصویر) با لاگ تشخیصی."""
        if sys.platform != "win32":
            messagebox.showinfo(
                f"{APP_NAME_FA}",
                fa("چاپ آزمایشی فقط در نسخه‌ی ویندوز در دسترس است."),
                parent=self.root,
            )
            return
        printer = (
            self.app.ipp.target_printer
            or self.app.config.last_printer
            or (self._printer_names[0] if self._printer_names else "")
        )
        if not printer:
            messagebox.showwarning(
                f"{APP_NAME_FA}", fa("پرینتری انتخاب نشده است."), parent=self.root
            )
            return

        def go():
            return self.app.backend.print_test_page(printer)

        def done(result):
            def apply():
                if isinstance(result, Exception):
                    messagebox.showerror(
                        f"{APP_NAME_FA}", str(result), parent=self.root
                    )
                    return
                messagebox.showinfo(
                    f"{APP_NAME_FA}",
                    fa(
                        "چاپ آزمایشی ارسال شد.\n\n"
                        "روی کاغذ باید ببینید:\n"
                        "۱) کادر مشکی کلفت و متن انگلیسی «TEST PAGE»\n"
                        "۲) مربع قرمز با متن فارسی سفید\n\n"
                        "اگر فقط یکی چاپ شد یا هر دو سفید بود، "
                        "محتوای فایل زیر را بفرستید:"
                    )
                    + "\n"
                    + str(result),
                    parent=self.root,
                )

            self.root.after(0, apply)

        self._run_async(go, on_done=done)

    def _on_printer_select(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        name = self.tree.item(sel[0], "values")[0]
        self.app.ipp.target_printer = name
        self.app.config.last_printer = name
        self.app.config.save()
        self._update_target_label()

    def _update_target_label(self) -> None:
        target = self.app.ipp.target_printer
        if target:
            self.target_label.config(text=fa(f"مقصد چاپ اندروید (IPP): {target}"))
        else:
            self.target_label.config(
                text=fa("مقصد چاپ اندروید: پرینتر پیش‌فرض ویندوز")
            )

    def _on_mdns_toggle(self) -> None:
        self.app.config.mdns_enabled = bool(self.mdns_var.get())
        self.app.config.save()
        self._log(
            "کشف خودکار فعال شد؛ برای اعمال، سرور را یک‌بار متوقف و دوباره شروع کنید."
            if self.app.config.mdns_enabled
            else "کشف خودکار غیرفعال شد."
        )

    def _on_autostart_toggle(self) -> None:
        self.app.config.autostart_server = bool(self.autostart_var.get())
        self.app.config.save()

    def _on_winboot_toggle(self) -> None:
        self.app.config.run_with_windows = bool(self.winboot_var.get())
        self.app.config.save()
        try:
            _set_windows_startup(self.app.config.run_with_windows)
            self._log(
                "اجرا هنگام ورود به ویندوز فعال شد."
                if self.app.config.run_with_windows
                else "اجرا هنگام ورود به ویندوز غیرفعال شد."
            )
        except Exception as exc:  # noqa: BLE001
            self._log(f"خطا در تنظیم اجرای خودکار: {exc}")

    # ---------- نوای تسک (تری) ----------

    @staticmethod
    def _make_tray_image():
        """آیکون ساده‌ی پرینتر برای نوای تسک."""
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((4, 4, 60, 60), radius=12, fill=(29, 78, 216, 255))
        d.rectangle((18, 12, 46, 26), fill=(255, 255, 255, 255))  # کاغذ بالا
        d.rectangle((10, 24, 54, 46), fill=(255, 255, 255, 255))  # بدنه
        d.rectangle((16, 40, 48, 56), fill=(219, 234, 254, 255))  # کاغذ خروج
        d.rectangle((46, 28, 51, 33), fill=(34, 197, 94, 255))    # چراغ سبز
        return img

    def _tray_start(self) -> None:
        """ایجاد آیکون در نوای تسک (فقط ویندوز و در صورت دسترسی)."""
        if sys.platform != "win32" or self._tray_icon is not None:
            return
        try:
            import pystray

            menu = pystray.Menu(
                pystray.MenuItem(fa("نمایش پنجره"), self._tray_open, default=True),
                pystray.MenuItem(fa("خروج"), self._tray_quit),
            )
            self._tray_icon = pystray.Icon(
                "printbridge", self._make_tray_image(), fa("پرینت‌بریج"), menu
            )
            self._tray_icon.run_detached()
        except Exception:  # noqa: BLE001
            self._tray_icon = None

    def _tray_stop(self) -> None:
        icon = self._tray_icon
        self._tray_icon = None
        if icon is not None:
            try:
                icon.stop()
            except Exception:  # noqa: BLE001
                pass

    def _tray_open(self) -> None:
        # از نخ آیکون به صف callbackها → در نخ اصلی اجرا می‌شود
        with self._pending_lock:
            self._pending.append((self._show_window, None))

    def _tray_quit(self) -> None:
        with self._pending_lock:
            self._pending.append((self._quit, None))

    def _show_window(self, _result=None) -> None:
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except Exception:  # noqa: BLE001
            pass

    def _quit(self, _result=None) -> None:
        self._tray_stop()
        try:
            self.app.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.root.destroy()
        except Exception:  # noqa: BLE001
            pass

    def _on_tray_toggle(self) -> None:
        enabled = bool(self.tray_var.get())
        self.app.config.tray_mode = enabled
        self.app.config.save()
        if enabled:
            self._tray_start()
            if self._tray_icon is not None:
                self._log("با بستن پنجره، برنامه در نوای تسک می‌ماند.")
            else:
                self._log("نوای تسک در دسترس نیست.")
        else:
            self._tray_stop()
            self._log("کوچک‌شدن به نوای تسک غیرفعال شد.")

    def _on_apply_port(self) -> None:
        try:
            port = int(self.port_var.get())
            if not (1024 <= port <= 65535):
                raise ValueError
        except ValueError:
            messagebox.showwarning(
                f"{APP_NAME_FA}", fa("پورت باید بین ۱۰۲۴ تا ۶۵۵۳۵ باشد."),
                parent=self.root,
            )
            return
        self.app.config.web_port = port
        self.app.config.save()

        def apply():
            was_running = self.app.running
            if was_running:
                self.app.stop()
                if self.app.start():
                    return "ok-restarted"
                return self.app.last_error or "خطا"
            return "ok"

        def done(result):
            def apply_ui():
                if result == "ok":
                    self._log(f"پورت {port} ذخیره شد.")
                elif result == "ok-restarted":
                    self._log(f"پورت {port} اعمال شد؛ سرور دوباره اجرا شد.")
                else:
                    messagebox.showerror(
                        f"{APP_NAME_FA}", str(result), parent=self.root
                    )
                self._update_status()

            self.root.after(0, apply_ui)

        self._run_async(apply, on_done=done)

    # ---------- به‌روزرسانی دوره‌ای ----------

    def _refresh_printers(self) -> None:
        def fetch():
            return self.app.backend.list_printers()

        def done(result):
            def apply():
                if isinstance(result, Exception):
                    self._log(f"خطا در خواندن پرینترها: {result}")
                    return
                self.tree.delete(*self.tree.get_children())
                self._printer_names = []
                for p in result:
                    status_fa = {
                        "ready": "آماده",
                        "busy": "مشغول",
                        "offline": "آفلاین",
                        "error": "خطا",
                    }.get(p.status, p.status)
                    if p.is_default:
                        status_fa += " · پیش‌فرض"
                    # Tk باید-به-راستی-به-چپ (bidi) ندارد؛ متن باید
                    # قبلاً شکل‌دهی/ترتیب‌بصری شده باشد (fa)
                    self.tree.insert(
                        "", "end", values=(fa(p.name), fa(status_fa))
                    )
                    self._printer_names.append(p.name)
                # انتخاب مقصد
                target = self.app.ipp.target_printer
                if not target or target not in self._printer_names:
                    target = self.app.config.last_printer
                if target in self._printer_names:
                    self.app.ipp.target_printer = target
                    idx = self._printer_names.index(target)
                    iid = self.tree.get_children()[idx]
                    self.tree.selection_set(iid)
                self._update_target_label()

            self.root.after(0, apply)

        self._run_async(fetch, on_done=done)

    def _update_status(self) -> None:
        running = self.app.running
        if running:
            if self.app.jobs.active_count() > 0:
                self.status_dot.config(fg="#f59e0b")
                self.status_label.config(
                    text=fa("فعال — در حال پردازش چاپ"), fg="#166534"
                )
            else:
                self.status_dot.config(fg="#22c55e")
                self.status_label.config(text=fa("فعال — آمادهٔ چاپ"), fg="#166534")
            self.toggle_btn.config(text=fa("توقف اشتراک"))
        else:
            self.status_dot.config(fg="#94a3b8")
            self.status_label.config(text=fa("غیرفعال"), fg="#64748b")
            self.toggle_btn.config(text=fa("شروع اشتراک"))

        active = self.app.jobs.active_count()
        total = len(self.app.jobs.list_jobs(limit=1000))
        self.jobs_label.config(
            text=fa(f"کارهای فعال: {active} · کارهای ثبت‌شده: {total}")
        )

        # آدرس‌ها + QR
        if running:
            urls = self.app.urls()
            if urls != self._last_urls:
                self._last_urls = urls
                for w in self.url_frame.winfo_children():
                    w.destroy()
                for u in urls:
                    tk.Label(
                        self.url_frame, text=u, anchor="e", fg="#1d4ed8",
                        font=("Consolas", 9), cursor="hand2",
                    ).pack(fill="x")
                self._show_qr(urls[0] if urls else "")

    def _show_qr(self, url: str) -> None:
        if not url:
            self.qr_label.config(image="", text="")
            self._qr_photo = None
            return
        try:
            import qrcode
            from PIL import Image, ImageTk

            qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M)
            qr.add_data(url)
            qr.make(fit=True)
            raw = qr.make_image(fill_color="black", back_color="white")
            img = raw.get_image() if hasattr(raw, "get_image") else raw
            img = img.convert("RGB").resize((150, 150), Image.NEAREST)
            self._qr_photo = ImageTk.PhotoImage(img)
            self.qr_label.config(image=self._qr_photo, text="")
        except Exception:
            # بدون QR: فقط متن
            self.qr_label.config(
                image="", text=fa("برای وصل‌شدن،\nاین آدرس را\nدر گوشی باز کنید"),
                width=16, height=8, justify="center", font=("Segoe UI", 8),
            )

    def _tick(self) -> None:
        self._tick_count += 1
        try:
            self._drain_pending()
            self._update_status()
            if self._tick_count % 5 == 0:
                self._refresh_printers()
        except Exception:  # noqa: BLE001
            pass
        self.root.after(1000, self._tick)

    # ---------- اجرا ----------

    def run(self) -> None:
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        # شروع در نوای تسک فقط با گزینه‌ی --tray
        if self._start_in_tray:
            self._tray_start()
            if self._tray_icon is not None:
                self.root.withdraw()
        # شروع خودکار سرور
        if self.app.config.autostart_server:
            def go():
                return self.app.start()

            def done(result):
                def apply():
                    if result is True:
                        self._log("اشتراک‌گذاری به‌صورت خودکار آغاز شد.")
                    else:
                        self._log(self.app.last_error or "شروع خودکار ناموفق بود.")
                    self._update_status()

                self.root.after(0, apply)

            self._run_async(go, on_done=done)
        self.root.mainloop()

    def _on_close(self) -> None:
        # اگر «نوای تسک» فعال است، بستن = کوچک‌شدن (نه خروج)
        tray_var = getattr(self, "tray_var", None)
        if tray_var is not None and tray_var.get():
            self._tray_start()
            if self._tray_icon is not None:
                self.root.withdraw()
                return
        self._quit()


def _set_windows_startup(enabled: bool) -> None:
    """فایل دستور در پوشه‌ی Startup ویندوز (بدون نیاز به COM)."""
    import os
    from pathlib import Path

    if sys.platform != "win32":
        return
    startup = (
        Path(os.environ.get("APPDATA", ""))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
    )
    startup.mkdir(parents=True, exist_ok=True)
    target = startup / "PrintBridge.bat"
    if enabled:
        if getattr(sys, "frozen", False):
            exe = sys.executable
            cmd = f'@echo off\r\nstart "" "{exe}"\r\n'
        else:
            run_py = Path(__file__).resolve().parents[1] / "run.py"
            cmd = (
                f'@echo off\r\nstart "" "{sys.executable}" "{run_py}"\r\n'
            )
        target.write_text(cmd, encoding="utf-8")
    else:
        if target.exists():
            target.unlink()


def run(app, tray: bool = False) -> None:
    Gui(app, start_in_tray=tray).run()
