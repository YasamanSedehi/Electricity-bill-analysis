"""Font registration and selection for Tk and Matplotlib (offline: fonts ship in assets/fonts)."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Iterable

_FR_PRIVATE = 0x10  # font is available to this process only and removed when it exits


def enable_windows_dpi_awareness() -> bool:
    """Avoid blurry Tk text on high-DPI Windows screens. Call before creating the Tk root."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return True
    except Exception:
        return False


def _font_files(directory: Path) -> list[Path]:
    directory = Path(directory)
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if p.suffix.lower() in (".ttf", ".otf"))


def register_tk_fonts(directory: Path) -> list[str]:
    """Make fonts in ``directory`` usable by Tk (Windows only; elsewhere returns []).

    Call BEFORE creating the Tk root window.
    """
    if sys.platform != "win32":
        return []
    import ctypes

    registered = []
    for font_file in _font_files(directory):
        if ctypes.windll.gdi32.AddFontResourceExW(str(font_file), _FR_PRIVATE, 0) > 0:
            registered.append(font_file.name)
    return registered


def register_matplotlib_fonts(directory: Path) -> list[str]:
    """Register fonts with Matplotlib; returns the family names that became available."""
    from matplotlib import font_manager

    families = []
    for font_file in _font_files(directory):
        font_manager.fontManager.addfont(str(font_file))
        families.append(font_manager.FontProperties(fname=str(font_file)).get_name())
    return sorted(set(families))


def pick_tk_family(preferred: str | None, fallbacks: Iterable[str]) -> str | None:
    """First installed family among preferred + fallbacks (needs a Tk root to exist)."""
    from tkinter import font as tkfont

    available = {name.lower(): name for name in tkfont.families()}
    for name in [preferred, *fallbacks]:
        if name and name.lower() in available:
            return available[name.lower()]
    return None


def pick_matplotlib_family(candidates: Iterable[str]) -> str:
    """First candidate Matplotlib can actually find; DejaVu Sans (bundled, has Arabic glyphs) last."""
    from matplotlib import font_manager

    for name in candidates:
        try:
            font_manager.findfont(font_manager.FontProperties(family=name), fallback_to_default=False)
            return name
        except ValueError:
            continue
    return "DejaVu Sans"
