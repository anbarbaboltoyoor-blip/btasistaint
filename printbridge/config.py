"""ذخیره و بارگذاری تنظیمات برنامه."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path

DEFAULT_WEB_PORT = 8630


def config_dir() -> Path:
    """پوشه‌ی ذخیره‌ی تنظیمات (ویندوز: %APPDATA%\\PrintBridge)."""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / "PrintBridge"
    return Path.home() / ".config" / "printbridge"


@dataclass
class Config:
    web_port: int = DEFAULT_WEB_PORT
    mdns_enabled: bool = True
    autostart_server: bool = True
    run_with_windows: bool = False
    tray_mode: bool = False  # کوچک‌شدن به نوای تسک هنگام بستن پنجره
    last_printer: str = ""
    max_upload_mb: int = 100
    output_dir: str = ""  # فقط برای پلتفرم‌های غیر ویندوز (حالت توسعه)
    _path: Path = field(default=None, repr=False)  # type: ignore[assignment]

    @property
    def path(self) -> Path:
        return self._path or (config_dir() / "config.json")

    @classmethod
    def load(cls) -> "Config":
        cfg = cls()
        try:
            raw = json.loads(cfg.path.read_text(encoding="utf-8"))
            for key, value in raw.items():
                if hasattr(cfg, key) and key != "_path":
                    setattr(cfg, key, value)
        except (OSError, ValueError):
            pass
        cfg._path = config_dir() / "config.json"
        return cfg

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            data = {k: v for k, v in asdict(self).items() if not k.startswith("_")}
            self.path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            pass
