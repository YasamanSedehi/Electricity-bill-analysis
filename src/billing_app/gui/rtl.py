"""Right-to-left (Persian) text helpers.

What each display layer does with Persian text (verified in Phase 1 on the
project owner's Windows machine):

* Tk on Windows - ``rtl_mode = "native"`` (the default). Windows itself joins the
  letters and puts Persian text in right-to-left order, so pass text through
  unchanged. Pre-shaping it (arabic-reshaper + python-bidi) makes the result
  garbled, because the text then gets reordered a second time.
  The one weakness: an English word inside a Persian sentence. Windows lays the
  line out left-to-right, so the English word can land at the wrong end.
  Design rule for the GUI: keep Latin letters out of Persian strings (use
  ``UNIT_KWH`` instead of "kWh"). Where English cannot be avoided, ``fix_rtl``
  wraps the line in explicit direction embeddings (RLE + LRE ... PDF, confirmed
  on the project owner's machine in smoke_04, row 3).
* Matplotlib >= 3.11 bundles libraqm and does the same job itself, so it also
  gets raw text. Because a Persian letter in front of a number makes the Unicode
  bidi algorithm reverse "260 kWh" into "kWh 260", ``chart_text`` puts an
  invisible left-to-right mark in front of each Latin/number run.
* ``manual`` mode / ``shape_text`` (reshape + bidi done in Python) stays as a
  fallback for toolkits that do no text layout at all (Matplotlib < 3.11,
  Tk builds on other platforms).
"""
from __future__ import annotations

import re

try:
    import arabic_reshaper
except ImportError:  # pragma: no cover - depends on the environment
    arabic_reshaper = None  # type: ignore[assignment]

try:
    from bidi import get_display  # python-bidi >= 0.5
except ImportError:
    try:
        from bidi.algorithm import get_display  # python-bidi 0.4.x
    except ImportError:  # pragma: no cover - depends on the environment
        get_display = None  # type: ignore[assignment]

VALID_MODES = ("manual", "native")
_mode = "native"

LRM = "\u200e"  # LEFT-TO-RIGHT MARK: invisible, keeps the text after it in left-to-right order
RLE = "\u202b"  # RIGHT-TO-LEFT EMBEDDING
LRE = "\u202a"  # LEFT-TO-RIGHT EMBEDDING
PDF = "\u202c"  # POP DIRECTIONAL FORMATTING (closes an embedding)
UNIT_KWH = "\u06a9\u06cc\u0644\u0648\u0648\u0627\u062a\u200c\u0633\u0627\u0639\u062a"  # Persian "kWh", the unit used on the real bill

_PERSIAN_DIGITS = "".join(chr(0x06F0 + i) for i in range(10))
_ARABIC_INDIC_DIGITS = "".join(chr(0x0660 + i) for i in range(10))
_TO_PERSIAN = str.maketrans("0123456789", _PERSIAN_DIGITS)
_TO_ASCII = str.maketrans(_PERSIAN_DIGITS + _ARABIC_INDIC_DIGITS, "0123456789" * 2)

_ARABIC_SCRIPT = re.compile("[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]")
# A "run" is letters/digits, optionally joined by spaces or . , : / % _ - (e.g. "260 kWh", "12:30", "1405/08/19").
_LATIN_RUN = re.compile("\u200e?[A-Za-z0-9\u06f0-\u06f9]+(?:[ .,:/%_-]+[A-Za-z0-9\u06f0-\u06f9]+)*%?")  # optional existing LRM is part of the match
_HAS_ASCII_ALNUM = re.compile("[A-Za-z0-9]")


def set_rtl_mode(mode: str) -> None:
    global _mode
    if mode not in VALID_MODES:
        raise ValueError(f"rtl_mode must be one of {VALID_MODES}, got {mode!r}")
    _mode = mode


def get_rtl_mode() -> str:
    return _mode


def init_from_settings(settings) -> str:
    set_rtl_mode(str(settings.get("ui.rtl_mode", "native")))
    return _mode


def libraries_available() -> bool:
    return arabic_reshaper is not None and get_display is not None


def _require_libraries() -> None:
    if not libraries_available():
        raise ImportError(
            "Persian text support needs 'arabic-reshaper' and 'python-bidi' "
            "(pip install arabic-reshaper python-bidi)."
        )


def reshape_only(text: str) -> str:
    """Join Persian letters into their presentation forms (no reordering)."""
    _require_libraries()
    return "\n".join(arabic_reshaper.reshape(line) for line in str(text).split("\n"))


def shape_text(text: str) -> str:
    """Reshape and reorder text for display in a widget that has no RTL support."""
    if not text:
        return ""
    _require_libraries()
    return "\n".join(get_display(arabic_reshaper.reshape(line)) for line in str(text).split("\n"))


def embed_latin_runs(text: str) -> str:
    """Make a Persian line that contains English/ASCII runs display correctly in Tk on Windows.

    "<Persian> 260 kWh" becomes RLE + "<Persian> " + LRE + "260 kWh" + PDF + PDF, line by line.
    Lines that are Persian-only, or contain no Persian at all, are returned unchanged, and
    lines that already contain an embedding are not wrapped twice.
    """
    if text is None:
        return ""

    def wrap_line(line: str) -> str:
        if not _ARABIC_SCRIPT.search(line) or RLE in line:
            return line
        found = False

        def wrap_run(match: re.Match) -> str:
            nonlocal found
            run = match.group(0).lstrip(LRM)
            if not _HAS_ASCII_ALNUM.search(run):
                return run
            found = True
            return LRE + run + PDF

        wrapped = _LATIN_RUN.sub(wrap_run, line)

        # A line starting with Persian/Arabic-Indic digits needs
        # an explicit RTL direction, even if it contains no Latin text.
        starts_with_number = bool(
            re.match(r"^\s*[\u06f0-\u06f9\u0660-\u0669]", line)
        )

        return RLE + wrapped + PDF if found or starts_with_number else line
    return "\n".join(wrap_line(line) for line in str(text).split("\n"))


def fix_rtl(text: str) -> str:
    """Prepare text for a Tk widget according to the configured RTL mode."""
    if text is None:
        return ""
    return embed_latin_runs(text) if _mode == "native" else shape_text(text)


def mark_latin_runs(text: str) -> str:
    """Keep each Latin/number run (e.g. "260 kWh") in reading order inside Persian text.

    Puts an invisible LRM in front of every run that contains an ASCII letter or digit.
    Text without Persian characters, and runs made only of Persian digits, are left alone.
    Safe to call twice.
    """
    if text is None:
        return ""
    text = str(text)
    if not _ARABIC_SCRIPT.search(text):
        return text

    def mark(match: re.Match) -> str:
        run = match.group(0)
        if run.startswith(LRM) or not _HAS_ASCII_ALNUM.search(run):
            return run  # already marked, or only Persian digits
        return LRM + run

    return _LATIN_RUN.sub(mark, text)


def matplotlib_native_layout() -> bool:
    """True when this Matplotlib (>= 3.11) lays out Persian itself through its bundled libraqm."""
    try:
        from matplotlib import ft2font
    except ImportError:
        return False
    return bool(getattr(ft2font, "__libraqm_version__", None))


def chart_text(text: str) -> str:
    """Prepare text for Matplotlib: raw text plus LRM marks, or reshape + bidi on old versions."""
    if text is None:
        return ""
    if matplotlib_native_layout():
        return mark_latin_runs(text)
    return shape_text(text)


def to_persian_digits(text: str) -> str:
    """'260 kWh' -> Persian-digit form (letters unchanged)."""
    return str(text).translate(_TO_PERSIAN)


def to_ascii_digits(text: str) -> str:
    """Convert Persian and Arabic-Indic digits to ASCII (for validating typed customer IDs)."""
    return str(text).translate(_TO_ASCII)
