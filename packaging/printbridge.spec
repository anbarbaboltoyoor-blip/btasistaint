# -*- mode: python ; coding: utf-8 -*-
"""فایل ساخت exe با PyInstaller — اجرا: pyinstaller packaging/printbridge.spec"""

import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 — SPECPATH توسط PyInstaller

block_cipher = None

a = Analysis(
    [str(ROOT / "run.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        # فایل‌های رابط وب
        (str(ROOT / "printbridge" / "web" / "static"), "printbridge/web/static"),
    ],
    hiddenimports=[
        "arabic_reshaper",
        "bidi.algorithm",
        "bidi",
        "pypdfium2",
        "qrcode",
        "qrcode.image.pil",
        "qrcode.image.styledpil",
        "qrcode.image.styles.moduledrawers",
        "PIL.ImageTk",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter.test", "unittest", "pydoc"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="PrintBridge",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,       # بدون کنسول (نسخه‌ی ویندوزی)
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)
