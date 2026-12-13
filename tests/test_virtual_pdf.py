"""تست ذخیره‌ی مستقیم PDF برای پرینترهای مجازی (PORTPROMPT) — بدون ویندوز."""

from PIL import Image

from printbridge.platform_win import WindowsBackend


def test_media_short_inches():
    assert WindowsBackend.media_short_inches("iso_a4_210x297mm") == 8.27
    assert WindowsBackend.media_short_inches("iso_a5_148x210mm") == 5.83
    assert WindowsBackend.media_short_inches("na_letter_8.5x11in") == 8.5
    assert WindowsBackend.media_short_inches("") == 8.27
    assert WindowsBackend.media_short_inches(None) == 8.27


def test_save_as_pdf_creates_valid_file(tmp_path):
    pages = [Image.new("RGB", (620, 877), (240, 240, 240)) for _ in range(2)]
    calls = []
    WindowsBackend._save_as_pdf(
        "Microsoft Print to PDF",
        pages,
        "تست چاپ",
        None,
        lambda done, total: calls.append((done, total)),
        "iso_a4_210x297mm",
        1,
        out_dir=tmp_path,
    )
    files = list(tmp_path.glob("*.pdf"))
    assert len(files) == 1
    assert files[0].read_bytes()[:5] == b"%PDF-"
    assert calls and calls[-1] == (2, 2)


def test_save_as_pdf_respects_copies(tmp_path):
    from printbridge.platform_base import JobCanceled
    import threading

    pages = [Image.new("RGB", (100, 140), (200, 30, 30))]
    event = threading.Event()
    event.set()
    try:
        WindowsBackend._save_as_pdf(
            "Microsoft Print to PDF", pages, "x", event, None, None, 1, out_dir=tmp_path
        )
        raise AssertionError("باید لغو می‌شد")
    except JobCanceled:
        pass
