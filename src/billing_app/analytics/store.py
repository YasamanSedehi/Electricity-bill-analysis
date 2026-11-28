"""Replaces the analytics_* tables in SQL Server with the contents of an AnalyticsResult.

Everything happens in ONE transaction: the admin dashboard either sees the previous complete set of tables or the new
complete set, never a half-refreshed mixture. ``analytics_runs`` is the exception: it only ever gains a row (history).
"""
from __future__ import annotations

from datetime import datetime

from billing_app.analytics.spec import TABLE_COLUMNS, AnalyticsResult
from billing_app.db.rows import insert_statement

RUN_COLUMNS = (
    "run_id", "engine", "started_at", "finished_at", "duration_seconds", "source", "bills_read", "customers_read",
    "spark_version", "notes",
)


def replace_tables(conn, result: AnalyticsResult, *, source: str, started_at: datetime, finished_at: datetime, notes: str = "",
                   verbose: bool = False) -> int:
    """Delete and refill every result table, then log the run. Returns the new run_id. ``conn`` must not be in autocommit mode.

    ``verbose=True`` prints every statement (useful when a table is rejected; off by default so the dashboard log stays readable)."""
    say = print if verbose else (lambda *args, **kwargs: None)
    cursor = conn.cursor()
    cursor.fast_executemany = True
    try:
        for table, columns in TABLE_COLUMNS.items():
            say(f"\nWriting table: {table}")
            cursor.execute(f"DELETE FROM dbo.{table}")
            say(f"  DELETE passed: {table}")
            rows = result.tables[table]
            if rows:
                sql = insert_statement(table, columns)
                say(f"  INSERT SQL: {sql}")
                say(f"  Rows: {len(rows)}")
                cursor.executemany(sql, rows)
                say(f"  INSERT passed: {table}")
        run_id = int(cursor.execute("SELECT COALESCE(MAX(run_id), 0) + 1 FROM dbo.analytics_runs").fetchone()[0])
        cursor.execute(
            insert_statement("analytics_runs", RUN_COLUMNS),
            run_id, result.engine, started_at, finished_at, round(result.meta.get("seconds", 0.0), 2), source[:260],
            int(result.meta.get("bills_read", 0)), int(result.meta.get("customers_read", 0)), result.meta.get("spark_version"), notes[:400] or None,
        )
        conn.commit()
        return run_id
    except Exception:
        conn.rollback()
        raise


def latest_run(conn) -> dict | None:
    """The most recent analytics run as a dict, or None when analytics have never been run."""
    row = conn.cursor().execute(
        f"SELECT TOP 1 {', '.join(RUN_COLUMNS)} FROM dbo.analytics_runs ORDER BY run_id DESC"
    ).fetchone()
    return None if row is None else dict(zip(RUN_COLUMNS, tuple(row)))
