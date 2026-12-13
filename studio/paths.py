"""Where things live on this computer. Program files, user settings and projects are kept apart."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

APP_NAME = "RoastStudio"
PACKAGE_DIR = Path(__file__).resolve().parent
REPO_DIR = PACKAGE_DIR.parent
STATIC_DIR = PACKAGE_DIR / "static"


def app_data() -> Path:
    """Settings, secrets, the shared glossary and logs. ROAST_STUDIO_HOME moves it (used by tests)."""
    override = os.environ.get("ROAST_STUDIO_HOME")
    if override:
        base = Path(override)
    elif sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP_NAME
    else:
        base = Path.home() / ".local" / "share" / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


def default_projects_root() -> Path:
    return Path.home() / "Documents" / "烤肉工作台"


def bundled_bin() -> Path:
    """Optional folder next to the program for ffmpeg.exe and friends."""
    return REPO_DIR / "bin"


_WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def safe_name(text: str, fallback: str = "未命名") -> str:
    """A file or folder name the user can recognise that Windows accepts."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", text).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)[:80].strip(" .")
    if not cleaned or cleaned.lower() in _WINDOWS_RESERVED:
        return fallback
    return cleaned


def unique_path(path: Path) -> Path:
    """`path`, or `path (2)`, `path (3)`… when it already exists. Nothing is ever overwritten silently."""
    if not path.exists():
        return path
    for number in range(2, 10000):
        candidate = path.with_name(f"{path.stem} ({number}){path.suffix}")
        if not candidate.exists():
            return candidate
    raise FileExistsError(str(path))
