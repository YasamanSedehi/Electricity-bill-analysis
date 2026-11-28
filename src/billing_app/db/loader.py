"""Loads a generated dataset into SQL Server and reads back checksums and lookup timings.

Speed comes from three things: pyodbc's ``fast_executemany`` (one round trip per batch instead of per row),
rows inserted in clustered-index order (the generator sorts them), and the four secondary indexes being disabled
during the load and rebuilt afterwards. Every batch is committed, so the transaction log stays small.
"""
from __future__ import annotations

import time
from typing import Callable, Iterator

import numpy as np

from billing_app.db.rows import BILL_COLUMNS, CUSTOMER_COLUMNS, insert_statement

# (index name, table): fixed names from sql/03_indexes.sql, never user input
SECONDARY_INDEXES = (
    ("IX_customers_region", "customers"),
    ("IX_customers_category", "customers"),
    ("IX_bills_status_due", "bills"),
    ("IX_bills_period", "bills"),
)
DEFAULT_BATCH_SIZE = 25_000

LoadProgress = Callable[[str, int, int, float], None]  # (table, rows done, rows total, seconds elapsed)


def iter_batches(columns: dict[str, np.ndarray], column_order: tuple[str, ...], batch_size: int) -> Iterator[list[tuple]]:
    """Yield lists of row tuples, converting NumPy values to plain Python ones (int, str, date, None) batch by batch."""
    total = len(columns[column_order[0]])
    for start in range(0, total, batch_size):
        stop = min(total, start + batch_size)
        yield list(zip(*(columns[name][start:stop].tolist() for name in column_order)))


def bulk_insert(
    conn,
    table: str,
    column_order: tuple[str, ...],
    columns: dict[str, np.ndarray],
    batch_size: int = DEFAULT_BATCH_SIZE,
    progress: LoadProgress | None = None,
) -> int:
    """Insert all rows of ``columns`` into dbo.<table>; returns the number of rows inserted."""
    cursor = conn.cursor()
    cursor.fast_executemany = True
    statement = insert_statement(table, column_order)
    total = len(columns[column_order[0]])
    started = time.perf_counter()
    done = 0
    for batch in iter_batches(columns, column_order, batch_size):
        cursor.executemany(statement, batch)
        conn.commit()
        done += len(batch)
        if progress:
            progress(table, done, total, time.perf_counter() - started)
    return done


def row_counts(conn) -> dict[str, int]:
    cursor = conn.cursor()
    return {t: int(cursor.execute(f"SELECT COUNT_BIG(*) FROM dbo.{t}").fetchone()[0]) for t in ("customers", "bills")}


def clear_data(conn) -> None:
    """Remove all customers and bills (reference tables stay). TRUNCATE is instant; customers need DELETE (FK target)."""
    cursor = conn.cursor()
    cursor.execute("TRUNCATE TABLE dbo.bills")
    cursor.execute("DELETE FROM dbo.customers")
    conn.commit()


def set_secondary_indexes(conn, enabled: bool) -> None:
    """Disable (before a big load) or rebuild (after it) the non-clustered indexes."""
    cursor = conn.cursor()
    action = "REBUILD" if enabled else "DISABLE"
    for name, table in SECONDARY_INDEXES:
        cursor.execute(f"ALTER INDEX {name} ON dbo.{table} {action}")
    conn.commit()


def load_dataset(conn, dataset, batch_size: int = DEFAULT_BATCH_SIZE, progress: LoadProgress | None = None) -> dict[str, float]:
    """Load customers, then bills. The tables must be empty (see ``clear_data``). Returns seconds per step."""
    seconds: dict[str, float] = {}
    clock = time.perf_counter()
    set_secondary_indexes(conn, enabled=False)
    try:
        bulk_insert(conn, "customers", CUSTOMER_COLUMNS, dataset.customers, batch_size, progress)
        seconds["customers"] = time.perf_counter() - clock
        clock = time.perf_counter()
        bulk_insert(conn, "bills", BILL_COLUMNS, dataset.bills, batch_size, progress)
        seconds["bills"] = time.perf_counter() - clock
    finally:  # even after a failed load the indexes must come back
        clock = time.perf_counter()
        set_secondary_indexes(conn, enabled=True)
        seconds["index rebuild"] = time.perf_counter() - clock
    return seconds


def sql_checksums(conn) -> dict:
    """The same figures as ``datagen.validate.checksums``, computed by SQL Server."""
    cursor = conn.cursor()
    c_rows, c_sum = cursor.execute("SELECT COUNT_BIG(*), COALESCE(SUM(customer_id), 0) FROM dbo.customers").fetchone()
    b = cursor.execute(
        "SELECT COUNT_BIG(*), COALESCE(SUM(CAST(consumption_kwh AS BIGINT)), 0), COALESCE(SUM(consumption_charge), 0), "
        "COALESCE(SUM(total_amount), 0), COALESCE(SUM(payable_amount), 0), COALESCE(SUM(previous_credit), 0) FROM dbo.bills"
    ).fetchone()
    statuses = cursor.execute("SELECT payment_status, COUNT_BIG(*) FROM dbo.bills GROUP BY payment_status").fetchall()
    return {
        "customers": int(c_rows),
        "bills": int(b[0]),
        "sum_customer_id": int(c_sum),
        "sum_consumption_kwh": int(b[1]),
        "sum_consumption_charge": int(b[2]),
        "sum_total_amount": int(b[3]),
        "sum_payable_amount": int(b[4]),
        "sum_previous_credit": int(b[5]),
        "status_counts": {str(status): int(n) for status, n in statuses},
    }


def measure_lookup(conn, customer_ids: list[int]) -> list[float]:
    """Milliseconds for the customer screen's two queries (customer row + full bill history), one entry per ID."""
    cursor = conn.cursor()
    timings = []
    for customer_id in customer_ids:
        started = time.perf_counter()
        cursor.execute(f"SELECT {', '.join(CUSTOMER_COLUMNS)} FROM dbo.customers WHERE customer_id = ?", customer_id).fetchone()
        cursor.execute(
            f"SELECT {', '.join(BILL_COLUMNS)} FROM dbo.bills WHERE customer_id = ? ORDER BY jalali_year, jalali_month", customer_id
        ).fetchall()
        timings.append((time.perf_counter() - started) * 1000)
    return timings


def sample_customer_ids(conn, count: int, seed: int = 1) -> list[int]:
    """A reproducible random sample of customer IDs that exist in the database."""
    ids = [int(row[0]) for row in conn.cursor().execute("SELECT customer_id FROM dbo.customers").fetchall()]
    if not ids:
        return []
    rng = np.random.default_rng(seed)
    return rng.choice(ids, size=min(count, len(ids)), replace=False).tolist()
