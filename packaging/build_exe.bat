@echo off
REM ============================================
REM  ساخت نسخه‌ی قابل اجرای ویندوز (PrintBridge.exe)
REM  پیش‌نیاز: Python 3.10+ نصب‌شده روی ویندوز
REM ============================================
setlocal
cd /d "%~dp0.."

echo [1/3] نصب وابستگی‌ها...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto :error

echo [2/3] ساخت exe با PyInstaller...
python -m PyInstaller --noconfirm packaging\printbridge.spec
if errorlevel 1 goto :error

echo [3/3] تمام شد: dist\PrintBridge.exe
echo.
echo برای اجرا، فایل dist\PrintBridge.exe را باز کنید.
echo (در صورت نیاز، فایروال ویندوز را برای برنامه مجاز کنید)
pause
exit /b 0

:error
echo خطا در ساخت! پیام‌های بالا را بررسی کنید.
pause
exit /b 1
