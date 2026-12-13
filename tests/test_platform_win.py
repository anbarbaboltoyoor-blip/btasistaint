"""تست استخراج نام پرینتر از خروجی EnumPrinters — بدون نیاز به ویندوز/pywin32."""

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
