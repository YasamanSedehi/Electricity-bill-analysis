"""Runs the SQL scripts in sql/ against SQL Server and reports on the resulting schema.

The scripts use ``GO`` as a batch separator (as in SSMS / sqlcmd). pyodbc does not understand
``GO``, so ``split_batches`` cuts the text at those lines and each batch is executed on its own.
"""
from __future__ import annotations

import re
from pathlib import Path

from billing_app.config import PROJECT_ROOT
from billing_app.db.connection import quote_identifier

SQL_DIR = PROJECT_ROOT / "sql"
CREATE_DATABASE_SCRIPT = "01_create_database.sql"
SCHEMA_SCRIPTS = ("02_create_tables.sql", "03_indexes.sql", "04_analytics.sql")
DROP_SCRIPT = "90_drop_tables.sql"

# Core tables in dependency order (parents first). Used by drop/report code and the checks.
TABLES = ("regions", "tariff_categories", "tariff_tiers", "customers", "bills")
# Derived result tables of the Spark analytics (sql/04_analytics.sql); no foreign keys, replaced on every analytics run.
ANALYTICS_TABLES = (
    "analytics_runs", "analytics_kpis", "analytics_monthly", "analytics_yearly", "analytics_category", "analytics_province",
    "analytics_region", "analytics_zone_monthly", "analytics_top_customers", "analytics_distribution",
    "analytics_unpaid_aging", "analytics_top_debtors", "analytics_anomalies", "analytics_anomaly_eval",
)

_GO_LINE = re.compile(r"^[ \t]*GO[ \t]*(?:--.*)?$", re.IGNORECASE | re.MULTILINE)
_PLACEHOLDER = "{{DB_NAME}}"


def read_script(name: str, sql_dir: Path | None = None) -> str:
    return (sql_dir or SQL_DIR).joinpath(name).read_text(encoding="utf-8")


def render_script(text: str, database: str) -> str:
    """Substitute the database name (validated, so it cannot carry SQL)."""
    quote_identifier(database)  # raises ValueError for anything but a plain identifier
    return text.replace(_PLACEHOLDER, database)


def _is_comment_only(batch: str) -> bool:
    return not re.sub(r"--[^\n]*", "", batch).strip()


def split_batches(text: str) -> list[str]:
    """Split a script into executable batches at lines containing only GO; drop empty ones."""
    batches = [part.strip() for part in _GO_LINE.split(text)]
    return [batch for batch in batches if batch and not _is_comment_only(batch)]


def run_script(conn, text: str) -> int:
    """Execute every batch of ``text`` on ``conn``; returns the number of batches executed."""
    cursor = conn.cursor()
    batches = split_batches(text)
    for batch in batches:
        cursor.execute(batch)
        while cursor.nextset():  # drain extra result sets so the next batch can run
            pass
    return len(batches)


def create_database(master_conn, database: str) -> int:
    """Create the database (if missing). ``master_conn`` must be autocommit and point at master."""
    return run_script(master_conn, render_script(read_script(CREATE_DATABASE_SCRIPT), database))


def create_schema(conn, database: str) -> int:
    """Create tables and indexes (idempotent). ``conn`` must point at the target database."""
    return sum(run_script(conn, render_script(read_script(name), database)) for name in SCHEMA_SCRIPTS)


def drop_tables(conn, database: str) -> int:
    return run_script(conn, render_script(read_script(DROP_SCRIPT), database))


def table_row_counts(conn) -> dict[str, int | None]:
    """Row count per project table; None when the table does not exist."""
    counts: dict[str, int | None] = {}
    cursor = conn.cursor()
    for table in TABLES:
        exists = cursor.execute("SELECT OBJECT_ID(?, N'U')", f"dbo.{table}").fetchone()[0]
        counts[table] = cursor.execute(f"SELECT COUNT_BIG(*) FROM dbo.{table}").fetchone()[0] if exists else None
    return counts


def count_constraints(conn, table: str) -> dict[str, int]:
    """Number of CHECK / FOREIGN KEY / PRIMARY KEY / UNIQUE constraints on a table."""
    cursor = conn.cursor()
    row = cursor.execute(
        """
        SELECT
            (SELECT COUNT(*) FROM sys.check_constraints WHERE parent_object_id = OBJECT_ID(?)),
            (SELECT COUNT(*) FROM sys.foreign_keys      WHERE parent_object_id = OBJECT_ID(?)),
            (SELECT COUNT(*) FROM sys.key_constraints   WHERE parent_object_id = OBJECT_ID(?) AND type = 'PK'),
            (SELECT COUNT(*) FROM sys.key_constraints   WHERE parent_object_id = OBJECT_ID(?) AND type = 'UQ')
        """,
        f"dbo.{table}", f"dbo.{table}", f"dbo.{table}", f"dbo.{table}",
    ).fetchone()
    return {"check": row[0], "foreign_key": row[1], "primary_key": row[2], "unique": row[3]}


def column_names(conn, table: str) -> list[str]:
    cursor = conn.cursor()
    rows = cursor.execute(
        "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID(?) ORDER BY column_id", f"dbo.{table}"
    ).fetchall()
    return [row[0] for row in rows]
