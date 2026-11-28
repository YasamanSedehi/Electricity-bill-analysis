"""Jalali (Persian / Solar Hijri) calendar helpers, pure Python with no dependencies.

Why not a library: the billing engine and its tests must run anywhere, and the
conversion is small. The leap-year rule is the 33-year arithmetic rule (a year is
leap when ``year % 33`` is one of 1, 5, 9, 13, 17, 22, 26, 30). It agrees with the
official calendar for the modern era (for example 1399, 1403 and 1408 are leap
years) and is anchored on the known date 1400/01/01 = 2021-03-21.
Supported range: years 1300-1500. ``tests/test_jalali.py`` checks the anchors, a
full round trip, and (when ``jdatetime`` is installed) cross-checks the library.

Months 1-6 have 31 days, months 7-11 have 30 days, and month 12 has 29 days
(30 in a leap year).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache

MONTH_NAMES_FA = (
    "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
    "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
)

MIN_YEAR = 1300
MAX_YEAR = 1500

_LEAP_REMAINDERS = frozenset({1, 5, 9, 13, 17, 22, 26, 30})
_ANCHOR_YEAR = 1400
_ANCHOR_DATE = date(2021, 3, 21)  # 1400/01/01

_DIGIT_TRANSLATION = str.maketrans(
    "".join(chr(0x06F0 + i) for i in range(10)) + "".join(chr(0x0660 + i) for i in range(10)),
    "0123456789" * 2,
)
_PARSE = re.compile(r"^\s*(\d{4})[/-](\d{1,2})[/-](\d{1,2})\s*$")


def is_leap(year: int) -> bool:
    return year % 33 in _LEAP_REMAINDERS


def year_length(year: int) -> int:
    return 366 if is_leap(year) else 365


def days_in_month(year: int, month: int) -> int:
    if not 1 <= month <= 12:
        raise ValueError(f"month must be 1-12, got {month}")
    if month <= 6:
        return 31
    if month <= 11:
        return 30
    return 30 if is_leap(year) else 29


def _check_year(year: int) -> None:
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise ValueError(f"Jalali year {year} is outside the supported range {MIN_YEAR}-{MAX_YEAR}")


@lru_cache(maxsize=None)
def year_start(year: int) -> date:
    """Gregorian date of Farvardin 1 of the given Jalali year."""
    _check_year(year)
    current = _ANCHOR_DATE
    if year >= _ANCHOR_YEAR:
        for y in range(_ANCHOR_YEAR, year):
            current += timedelta(days=year_length(y))
    else:
        for y in range(year, _ANCHOR_YEAR):
            current -= timedelta(days=year_length(y))
    return current


@dataclass(frozen=True, order=True)
class JalaliDate:
    year: int
    month: int
    day: int

    def __post_init__(self) -> None:
        _check_year(self.year)
        if not 1 <= self.month <= 12:
            raise ValueError(f"invalid Jalali month: {self.month}")
        if not 1 <= self.day <= days_in_month(self.year, self.month):
            raise ValueError(f"invalid Jalali date: {self.year}/{self.month:02d}/{self.day:02d}")

    # --- conversions ---------------------------------------------------------
    def to_gregorian(self) -> date:
        offset = sum(days_in_month(self.year, m) for m in range(1, self.month)) + self.day - 1
        return year_start(self.year) + timedelta(days=offset)

    @classmethod
    def from_gregorian(cls, value: date) -> "JalaliDate":
        year = value.year - 621
        while value < year_start(year):
            year -= 1
        while value >= year_start(year + 1):
            year += 1
        remaining = (value - year_start(year)).days
        month = 1
        while remaining >= days_in_month(year, month):
            remaining -= days_in_month(year, month)
            month += 1
        return cls(year, month, remaining + 1)

    @classmethod
    def parse(cls, text: str) -> "JalaliDate":
        """Parse '1405/08/19' or '1405-8-19' (Persian digits accepted)."""
        match = _PARSE.match(str(text).translate(_DIGIT_TRANSLATION))
        if not match:
            raise ValueError(f"not a Jalali date (expected YYYY/MM/DD): {text!r}")
        return cls(int(match.group(1)), int(match.group(2)), int(match.group(3)))

    # --- helpers -------------------------------------------------------------
    def add_days(self, days: int) -> "JalaliDate":
        return JalaliDate.from_gregorian(self.to_gregorian() + timedelta(days=days))

    @property
    def month_name(self) -> str:
        return MONTH_NAMES_FA[self.month - 1]

    def __str__(self) -> str:
        return f"{self.year:04d}/{self.month:02d}/{self.day:02d}"


def to_gregorian(year: int, month: int, day: int) -> date:
    return JalaliDate(year, month, day).to_gregorian()


def from_gregorian(value: date) -> JalaliDate:
    return JalaliDate.from_gregorian(value)


def days_between(start: date, end: date) -> int:
    """Whole days from ``start`` to ``end`` (the billing-period length on the sample bill)."""
    return (end - start).days
