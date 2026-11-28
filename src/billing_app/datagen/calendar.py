"""Billing calendar: which Jalali months are billed and on which dates each customer's meter is read.

A bill covers the days between two consecutive readings (the sample bill: 1405/07/11 -> 1405/08/08 = 27 days),
so the reading dates of one customer form a chain: the start of one bill is the end of the previous one.
All dates are handled as Gregorian ordinals (``date.toordinal()``) in NumPy integer arrays.
"""
from __future__ import annotations

from datetime import date

import numpy as np

from billing_app.datagen.params import DataGenParams
from billing_app.domain import jalali

EPOCH_ORDINAL = date(1970, 1, 1).toordinal()


def previous_month(year: int, month: int) -> tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


def billing_months(end_year: int, end_month: int, months: int) -> list[tuple[int, int]]:
    """The ``months`` billed (year, month) pairs, oldest first, ending with (end_year, end_month)."""
    result = []
    year, month = end_year, end_month
    for _ in range(months):
        result.append((year, month))
        year, month = previous_month(year, month)
    return result[::-1]


def reading_ordinals(params: DataGenParams, reading_day: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Reading dates as Gregorian ordinals, shape (customers, months + 1).

    Column 0 is the opening reading (the month before the first bill); column k is the reading that ends bill k.
    Each customer reads on ``reading_day`` +/- a small random jitter, clipped to the length of the month.
    """
    months = billing_months(params.end_year, params.end_month, params.months)
    columns = [previous_month(*months[0]), *months]
    n = len(reading_day)
    jitter = rng.integers(-params.reading_jitter, params.reading_jitter + 1, size=(n, len(columns)))
    out = np.empty((n, len(columns)), dtype=np.int64)
    for j, (year, month) in enumerate(columns):
        first = jalali.to_gregorian(year, month, 1).toordinal()
        day = np.clip(reading_day + jitter[:, j], 1, jalali.days_in_month(year, month))
        out[:, j] = first + day - 1
    return out


def ordinals_to_dates(ordinals: np.ndarray) -> np.ndarray:
    """Gregorian ordinals -> ``datetime64[D]`` (what pyodbc, Arrow and Spark all understand as DATE)."""
    return (np.asarray(ordinals, dtype=np.int64) - EPOCH_ORDINAL).astype("datetime64[D]")


def dates_to_ordinals(dates: np.ndarray) -> np.ndarray:
    return dates.astype("datetime64[D]").astype(np.int64) + EPOCH_ORDINAL
