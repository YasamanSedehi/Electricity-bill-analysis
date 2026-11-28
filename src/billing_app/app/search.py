"""Text search that behaves the way a Persian-speaking admin expects, with no GUI and no database in it.

Three things make Persian search fail when done naively, and all three are handled here:

* **Digits.** The screen shows Persian digits (``۱۲۳۴``), the keyboard may type Latin (``1234``) or Arabic-Indic
  (``١٢٣٤``) digits, and the database holds Latin digits in IDs but Persian digits in addresses (``پلاک ۱۲``).
  ``normalize`` maps every digit to ASCII for comparing text that is already on the screen; ``text_variants`` gives
  both digit forms when the text goes to SQL.
* **Letters.** Arabic keyboards type ``ي`` and ``ك`` where Persian uses ``ی`` and ``ک``. They are mapped to the Persian letters.
* **Invisible characters and separators.** The zero-width non-joiner (half-space), direction marks, tatweel, vowel
  marks and the thousands separators (``٬`` and ``,``) are dropped, so ``1234567`` finds ``۱٬۲۳۴٬۵۶۷``.

Everything is pure functions, so it is tested directly (tests/test_search.py).
"""
from __future__ import annotations

from typing import Iterable, Sequence

from billing_app.gui import rtl

_LETTERS = str.maketrans({
    "\u064a": "\u06cc",  # ي -> ی
    "\u0649": "\u06cc",  # ى -> ی
    "\u0643": "\u06a9",  # ك -> ک
    "\u06c0": "\u0647",  # ۀ -> ه
})
_DROPPED = {ord(c): None for c in (
    "\u200c", "\u200d", "\u200e", "\u200f", "\u202a", "\u202b", "\u202c",  # zero-width joiners and direction marks
    "\u0640",  # tatweel
    "\u066c", ",",  # thousands separators
)}
_DROPPED.update({code: None for code in range(0x064B, 0x0660)})  # Arabic vowel marks


def normalize(text) -> str:
    """The form in which two pieces of text are compared: lower case, ASCII digits, Persian letters, no invisible characters."""
    if text is None:
        return ""
    cleaned = str(text).translate(_LETTERS).translate(_DROPPED)
    return " ".join(rtl.to_ascii_digits(cleaned).casefold().split())


def tokens(text) -> list[str]:
    """Words of a search box, normalised. ``"  علی   رضایی "`` -> ``["علی", "رضایی"]``. An empty box gives no tokens."""
    return normalize(text).split()


def matches(haystack: str, query_tokens: Sequence[str]) -> bool:
    """True when every token occurs in the (already normalised) haystack. No tokens matches everything."""
    return all(token in haystack for token in query_tokens)


def haystack(values: Iterable) -> str:
    """One normalised string for a row, cells separated by a space so a token cannot match across two cells."""
    return normalize(" ".join("" if v is None else str(v) for v in values))


def filter_indices(haystacks: Sequence[str], query: str) -> list[int]:
    """Indices of the rows (given as ``haystack`` strings) that match the search box text, in their original order."""
    query_tokens = tokens(query)
    if not query_tokens:
        return list(range(len(haystacks)))
    return [i for i, text in enumerate(haystacks) if matches(text, query_tokens)]


# ------------------------------------------------------------------------------------------------ for SQL
def like_escape(text: str) -> str:
    """Make ``text`` literal inside a LIKE pattern (use together with ``ESCAPE '\\'``): ``50%`` must not mean "50 and anything"."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("[", "\\[")


def text_variants(token: str) -> list[str]:
    """The token with ASCII digits and with Persian digits (only one entry when it has no digits), for columns that may hold either."""
    ascii_form = rtl.to_ascii_digits(token)
    persian_form = rtl.to_persian_digits(ascii_form)
    return [ascii_form] if persian_form == ascii_form else [ascii_form, persian_form]


def id_prefix_range(digits: str, width: int = 10) -> tuple[int, int] | None:
    """The numeric range of ``width``-digit IDs that start with ``digits`` (``"1234"`` -> 1234000000 .. 1234999999).

    A range on the key lets the database SEEK instead of scanning every row. ``None`` when no such ID can exist
    (too long, empty, or starting with 0).
    """
    if not digits or not digits.isdigit() or len(digits) > width or digits.startswith("0"):
        return None
    missing = width - len(digits)
    low = int(digits) * 10 ** missing
    return low, low + 10 ** missing - 1
