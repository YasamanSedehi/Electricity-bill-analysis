"""Phase 1, check 2: can Python talk to SQL Server Express?

Connects to the 'master' database (the ElectricityBilling database is created
in Phase 2), reads the server edition, bulk-inserts 20,000 rows into a temporary
table with fast_executemany and checks that Persian text survives the round trip.

    python scripts/smoke_02_sqlserver.py
"""
import _bootstrap  # noqa: F401

import socket
import sys

from billing_app.config import load_settings
from billing_app.db.connection import DatabaseConnectionError, connect, list_drivers
from billing_app.utils.smoke import Report, Status, Timer

PERSIAN_SAMPLE = "برق خانگی"  # "household electricity"; never printed to the console


def split_error(exc: Exception) -> tuple[str, str]:
    text = str(exc)
    main, _, hint = text.partition("\nHint: ")
    return main.replace("\n", " | ")[:450], hint


def main() -> int:
    report = Report("Phase 1 - SQL Server check")
    settings = load_settings()

    try:
        import pyodbc  # noqa: F401
    except ImportError:
        report.add("pyodbc", Status.FAIL, "not installed", "pip install -r requirements.txt")
        return report.finish()

    report.add("ODBC drivers", Status.INFO, ", ".join(list_drivers()) or "none")
    server = settings.require("sqlserver.server")
    auth = settings.require("sqlserver.auth")
    report.add("Target", Status.INFO, f"server {server}, authentication '{auth}'")

    try:
        conn = connect(settings, database="master", autocommit=True)
    except DatabaseConnectionError as exc:
        detail, hint = split_error(exc)
        report.add("Connect to master", Status.FAIL, detail, hint)
        return report.finish()

    try:
        cur = conn.cursor()
        edition, version = cur.execute(
            "SELECT CAST(SERVERPROPERTY('Edition') AS NVARCHAR(100)), "
            "CAST(SERVERPROPERTY('ProductVersion') AS NVARCHAR(50))"
        ).fetchone()
        report.add("Connect to master", Status.PASS, f"{edition}, version {version}")

        database = settings.require("sqlserver.database")
        exists = cur.execute("SELECT DB_ID(?)", database).fetchone()[0] is not None
        if exists:
            report.add(f"Database {database}", Status.PASS, "exists")
        else:
            report.add(f"Database {database}", Status.INFO, "does not exist yet - that is expected; Phase 2 creates it")

        try:
            count = 20_000
            cur.execute("CREATE TABLE #smoke (id INT NOT NULL, name NVARCHAR(50) NOT NULL, amount BIGINT NOT NULL)")
            rows = [(i, f"{PERSIAN_SAMPLE} {i}", i * 1000) for i in range(count)]
            cur.fast_executemany = True
            timer = Timer()
            with timer:
                cur.executemany("INSERT INTO #smoke (id, name, amount) VALUES (?, ?, ?)", rows)
            stored, total = cur.execute("SELECT COUNT(*), SUM(amount) FROM #smoke").fetchone()
            name = cur.execute("SELECT name FROM #smoke WHERE id = 7").fetchone()[0]
            expected_total = sum(i * 1000 for i in range(count))
            if stored != count or total != expected_total:
                raise AssertionError(f"stored {stored} rows with total {total}")
            speed = count / timer.seconds if timer.seconds else float("inf")
            report.add("Bulk insert (fast_executemany)", Status.PASS, f"{count:,} rows in {timer.seconds:.2f}s (~{speed:,.0f} rows/s)")
            if name == f"{PERSIAN_SAMPLE} 7":
                report.add("Persian text round trip (NVARCHAR)", Status.PASS, "stored and read back unchanged")
            else:
                report.add("Persian text round trip (NVARCHAR)", Status.FAIL, "text changed in the database", "Make sure text columns use NVARCHAR, not VARCHAR.")
        except Exception as exc:  # noqa: BLE001
            report.add("Bulk insert / Unicode test", Status.FAIL, str(exc)[:450])
    finally:
        conn.close()

    host = settings.get("sqlserver.jdbc.host", "localhost")
    port = int(settings.get("sqlserver.jdbc.port", 1433))
    try:
        with socket.create_connection((host, port), timeout=2):
            report.add(f"TCP {host}:{port}", Status.PASS, "open (Spark JDBC demo is possible)")
    except OSError:
        report.add(
            f"TCP {host}:{port}",
            Status.INFO,
            "closed - only needed for the optional Spark JDBC demo",
            "To enable: SQL Server Configuration Manager > SQL Server Network Configuration > Protocols for SQLEXPRESS >\n"
            "TCP/IP = Enabled, IPAll: TCP Port = 1433, then restart the SQL Server service.",
        )

    code = report.finish()
    if code == 0:
        print("Next (visual checks): python scripts/smoke_04_persian_tk.py  and  python scripts/smoke_05_persian_matplotlib.py")
    return code


if __name__ == "__main__":
    sys.exit(main())
