#!/usr/bin/env python3
"""نقطه‌ی ورود پرینت‌بریج — اجرا با پنجره‌ی ویندوز یا حالت سرور."""

from __future__ import annotations

import argparse
import sys
import traceback


def _say(msg: str) -> None:
    """چاپ امن (در نسخه‌ی بدون کنسول، stdout ممکن است None باشد)."""
    out = sys.stdout
    if out is None:
        return
    try:
        print(msg, flush=True)
    except Exception:
        pass


def _err(msg: str) -> None:
    """چاپ خطا روی stderr (با fallback به stdout)."""
    err = sys.stderr
    if err is not None:
        try:
            print(msg, file=err, flush=True)
            return
        except Exception:
            pass
    _say(msg)


def _write_crash_log() -> None:
    """در نسخه‌ی فشرده‌شده (بدون کنسول) خطاها را در فایل بنویس."""
    import os
    import tempfile
    from pathlib import Path

    log = Path(tempfile.gettempdir()) / "printbridge-crash.log"
    try:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write("---- crash ----\n")
            fh.write(traceback.format_exc())
    except OSError:
        pass
    if getattr(sys, "frozen", False):
        try:
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(
                "پرینت‌بریج",
                f"خطای غیرمنتظره رخ داد.\nجزئیات در فایل زیر ذخیره شد:\n{log}",
            )
            root.destroy()
        except Exception:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="printbridge",
        description="پرینت‌بریج — اشتراک پرینتر ویندوز در شبکه برای اندروید",
    )
    parser.add_argument("--port", type=int, default=None, help="پورت سرور وب/IPP")
    parser.add_argument(
        "--no-gui", action="store_true", help="بدون پنجره (حالت سرور)"
    )
    parser.add_argument(
        "--no-mdns", action="store_true", help="غیرفعال‌کردن کشف خودکار mDNS"
    )
    parser.add_argument(
        "--no-autostart", action="store_true",
        help="سرور را خودکار شروع نکن (فقط در حالت سرور)",
    )
    parser.add_argument(
        "--tray", action="store_true",
        help="شروع در نوای تسک (پنجره کوچک‌شده در کنار ساعت)",
    )
    args = parser.parse_args()

    from printbridge.app import Application
    from printbridge.config import Config

    config = Config.load()
    if args.port:
        config.web_port = args.port
    if args.no_mdns:
        config.mdns_enabled = False

    app = Application(config)

    if args.no_gui:
        if not args.no_autostart and not app.start():
            _err(f"خطا: {app.last_error}")
            return 1
        _say("\n".join(app.info_lines()))
        _say("برای توقف، Ctrl+C بزنید.")
        try:
            import time

            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            app.stop()
        return 0

    try:
        from printbridge.gui import run as run_gui
    except ImportError as exc:
        _err(
            f"هشدار: رابط گرافیکی در دسترس نیست ({exc})؛ حالت سرور اجرا می‌شود."
        )
        if not app.start():
            _err(f"خطا: {app.last_error}")
            return 1
        _say("\n".join(app.info_lines()))
        try:
            import time

            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            app.stop()
        return 0

    try:
        run_gui(app, tray=args.tray)
    except Exception:
        _write_crash_log()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
