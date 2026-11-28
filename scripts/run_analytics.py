"""Phase 4: run the analytics on the Parquet data and refresh the analytics_* tables in SQL Server.

    python scripts/run_analytics.py                  # PySpark (the real thing)
    python scripts/run_analytics.py --engine pandas  # the pandas reference (no JVM start-up, but needs more RAM on big data)
    python scripts/run_analytics.py --no-sql         # compute and print only; leave SQL Server untouched

What it computes (details in docs/phase4_design.md): headline KPIs, monthly and yearly consumption trends,
consumption by category / province / electricity area / climate zone, the highest-consuming customers,
a consumption histogram, unpaid-bill aging and the biggest debtors, and unusual-consumption detection scored
against the anomalies injected by the data generator.

The tables are replaced in ONE transaction, so the admin dashboard never sees a half-updated set. This script is
also what the dashboard's "Refresh analytics" button will run (as a separate process, so the GUI never freezes).
"""
import _bootstrap  # noqa: F401

import argparse
import json
import sys
import time
from datetime import date, datetime
from pathlib import Path

from billing_app.analytics import spec, store
from billing_app.analytics.spec import AnalyticsResult
from billing_app.config import load_settings
from billing_app.datagen import export
from billing_app.datagen.params import load_params
from billing_app.db import connection as db
from billing_app.utils.smoke import Report, Status


def resolve_as_of(parquet_dir: Path) -> date:
    """The snapshot date used for 'overdue': from the manifest written by generate_data.py, else from datagen.toml."""
    try:
        return date.fromisoformat(export.read_manifest(parquet_dir)["as_of"])
    except (FileNotFoundError, KeyError, ValueError):
        return load_params().as_of


def run_engine(engine: str, settings, parquet_dir: Path, as_of: date, top_n: int, cache: bool) -> AnalyticsResult:
    if engine == "pandas":
        from billing_app.analytics import reference_pandas as ref

        bills, customers, regions = ref.load_inputs(parquet_dir)
        return ref.run_pandas(bills, customers, regions, as_of, top_n=top_n)

    from billing_app.spark import analytics_spark as sp
    from billing_app.spark.session import get_spark, stop_spark

    started = time.perf_counter()
    spark = get_spark(settings, app_name="electricity-analytics")
    startup = time.perf_counter() - started
    try:
        bills, customers, regions = sp.load_inputs(spark, parquet_dir)
        result = sp.run_spark(spark, bills, customers, regions, as_of, top_n=top_n, cache=cache)
        result.meta["spark_startup_seconds"] = startup
        return result
    finally:
        stop_spark(spark)


def format_kpi(value: float, unit: str) -> str:
    return f"{value:,.2f} %" if unit == "percent" else f"{value:,.0f} {unit}"


def print_summary(result: AnalyticsResult) -> None:
    print("\nHeadline numbers")
    for key, (value, unit) in result.kpis.items():
        print(f"  {key:<32}{format_kpi(value, unit):>28}")
    timings = result.meta.get("timings")
    if timings:
        print("\nSpark time per step (seconds)")
        for name, seconds in timings.items():
            print(f"  {name:<52}{seconds:>7.2f}")
        print(f"  {'JVM / session start-up (not included above)':<52}{result.meta.get('spark_startup_seconds', 0):>7.2f}")
        print(f"  cores available to Spark: {result.meta.get('default_parallelism')}, shuffle partitions: {result.meta.get('shuffle_partitions')}")
    evaluation = result.tables["analytics_anomaly_eval"]
    if evaluation:
        print("\nUnusual-consumption detector against the injected truth")
        print(f"  {'':<10}{'name':<16}{'unit':<11}{'total':>8}{'matched':>9}{'%':>8}")
        for kind, name, unit, total, matched, pct in evaluation:
            label = "precision" if kind == "RULE" else "recall"
            print(f"  {label:<10}{name:<16}{unit:<11}{total:>8,}{matched:>9,}{'-' if pct is None else f'{pct:>7.1f}%'}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--engine", choices=("spark", "pandas"), default="spark")
    parser.add_argument("--parquet-dir", type=Path, help="Parquet directory (default: paths.parquet_dir)")
    parser.add_argument("--no-sql", action="store_true", help="do not write to SQL Server")
    parser.add_argument("--top-n", type=int, default=spec.TOP_N, help="size of the top-customer / top-debtor lists")
    parser.add_argument("--no-cache", action="store_true", help="Spark: do not cache the joined data (less memory, slower)")
    args = parser.parse_args()

    report = Report("Phase 4 - analytics")
    settings = load_settings()
    parquet_dir = args.parquet_dir or settings.path("paths.parquet_dir")
    if not (parquet_dir / "bills").exists():
        report.add("Input", Status.FAIL, f"no Parquet data in {parquet_dir}", "Run: python scripts/generate_data.py --reload")
        return report.finish()
    as_of = resolve_as_of(parquet_dir)
    report.add("Input", Status.PASS, f"{parquet_dir} (snapshot date {as_of})")

    started_at = datetime.now()
    try:
        result = run_engine(args.engine, settings, parquet_dir, as_of, args.top_n, not args.no_cache)
    except ImportError as exc:
        report.add("Analytics", Status.FAIL, str(exc), "pip install pyspark pandas pyarrow")
        return report.finish()
    except Exception as exc:
        report.add("Analytics", Status.FAIL, f"{type(exc).__name__}: {str(exc)[:400]}",
                   "Run python scripts/smoke_01_spark.py to check Spark itself; otherwise please send me this output.")
        return report.finish()
    finished_at = datetime.now()
    report.add("Analytics", Status.PASS, f"{args.engine}: {result.meta['bills_read']:,} bills, {len(result.tables)} result tables, {result.meta['seconds']:.1f}s")
    print_summary(result)

    if args.no_sql:
        report.add("SQL Server", Status.INFO, "skipped (--no-sql)")
    else:
        database = str(settings.require("sqlserver.database"))
        try:
            with db.connection(settings, database=database, autocommit=False) as conn:
                run_id = store.replace_tables(conn, result, source=str(parquet_dir), started_at=started_at, finished_at=finished_at,
                                              notes=f"top_n={args.top_n}")
            rows = sum(len(r) for r in result.tables.values())
            report.add("SQL Server", Status.PASS, f"{len(spec.TABLE_COLUMNS)} analytics tables replaced ({rows:,} rows), run #{run_id}")
        except Exception as exc:
            message = db.explain_db_error(exc)
            hint = "Run: python scripts/setup_db.py   (it creates the analytics tables; your data is kept)" if "Invalid object name" in message else ""
            report.add("SQL Server", Status.FAIL, message, hint)

    status_file = settings.path("paths.data_dir") / "analytics" / "last_run.json"
    status_file.parent.mkdir(parents=True, exist_ok=True)
    status_file.write_text(json.dumps({
        "engine": result.engine, "started_at": started_at.isoformat(timespec="seconds"), "finished_at": finished_at.isoformat(timespec="seconds"),
        "seconds": round(result.meta["seconds"], 2), "bills": result.meta["bills_read"], "customers": result.meta["customers_read"],
        "kpis": {key: value for key, (value, _) in result.kpis.items()}, "timings": result.meta.get("timings", {}),
    }, indent=2), encoding="utf-8")
    print(f"\n  status file: {status_file}")
    if not report.has_failures:
        print("Next: python scripts/check_analytics.py   (checks Spark against the pandas reference and against SQL Server)")
    return report.finish()


if __name__ == "__main__":
    sys.exit(main())
