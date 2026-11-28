"""Phase 3: generate the synthetic dataset, validate it, write Parquet and load SQL Server.

    python scripts/generate_data.py --customers 2000 --reload      # quick trial run (24,000 bills)
    python scripts/generate_data.py --reload                       # the full dataset (100,000 customers, 1.2M bills)
    python scripts/generate_data.py --no-sql                       # Parquet only
    python scripts/generate_data.py --no-parquet --reload          # SQL Server only
    python scripts/generate_data.py --customers 417000 --no-sql --out-dir data/parquet_5m    # about 5M bills for the benchmark

Steps: generate in memory -> validate against every database rule (nothing is written if a rule is broken)
-> write Parquet + manifest -> load SQL Server -> compare SQL Server's totals with the in-memory totals.
Same seed = same data. The generator's parameters live in config/datagen.toml.
"""
import _bootstrap  # noqa: F401

import argparse
import sys
import time
from pathlib import Path

from billing_app.config import load_settings
from billing_app.datagen import export, validate
from billing_app.datagen.generator import generate_dataset
from billing_app.datagen.params import DataGenError, load_params, with_overrides
from billing_app.db import connection as db
from billing_app.db import loader
from billing_app.domain.regions import load_regions
from billing_app.domain.tariff import load_tariff
from billing_app.utils.smoke import Report, Status


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--customers", type=int, help="number of customers (default: config/datagen.toml)")
    parser.add_argument("--months", type=int, help="bills per customer (default: config/datagen.toml)")
    parser.add_argument("--seed", type=int, help="random seed (default: config/datagen.toml)")
    parser.add_argument("--no-faker", action="store_true", help="use only the built-in name lists")
    parser.add_argument("--no-sql", action="store_true", help="do not touch SQL Server")
    parser.add_argument("--no-parquet", action="store_true", help="do not write Parquet files")
    parser.add_argument("--reload", action="store_true", help="replace customers and bills already in SQL Server")
    parser.add_argument("--batch-size", type=int, default=loader.DEFAULT_BATCH_SIZE, help="rows per insert batch")
    parser.add_argument("--out-dir", type=Path, help="Parquet output directory (default: paths.parquet_dir)")
    args = parser.parse_args()

    report = Report("Phase 3 - data generation")
    settings = load_settings()
    out_dir = args.out_dir or settings.path("paths.parquet_dir")

    try:
        params = with_overrides(load_params(), customers=args.customers, months=args.months, seed=args.seed,
                                use_faker=False if args.no_faker else None)
        tariff, regions = load_tariff(), load_regions()
    except (DataGenError, ValueError, FileNotFoundError) as exc:
        report.add("Configuration", Status.FAIL, str(exc), "Fix config/datagen.toml, tariff.json or regions.json.")
        return report.finish()
    report.add("Configuration", Status.PASS, f"{params.customers:,} customers x {params.months} months = {params.customers * params.months:,} bills, seed {params.seed}")

    # ---- generate
    started = time.perf_counter()
    dataset = generate_dataset(params, regions, tariff, progress=lambda message: print(f"  {message}"))
    report.add("Generate", Status.PASS, f"{dataset.customer_count:,} customers, {dataset.bill_count:,} bills in {time.perf_counter() - started:.1f}s")

    # ---- validate before writing anything
    bill_problems = validate.bill_rule_violations(dataset.bills, dataset.customers["customer_id"])
    customer_problems = validate.customer_rule_violations(dataset.customers, regions, tariff)
    recompute_problems = validate.recompute_mismatches(tariff, dataset.bills, dataset.customers)
    problems = {**bill_problems, **customer_problems, **{f"recompute:{k}": v for k, v in recompute_problems.items()}}
    if problems:
        report.add("Validate", Status.FAIL, f"rule violations: {problems}", "This is a bug in the generator; nothing was written. Please send me this output.")
        return report.finish()
    report.add("Validate", Status.PASS, "every database rule holds; charges re-computed from the readings match")
    expected = validate.checksums(dataset.bills, dataset.customers)

    # ---- Parquet + manifest
    if args.no_parquet:
        manifest_path = export.write_manifest(out_dir, export.build_manifest(dataset, None))
        report.add("Parquet", Status.INFO, "skipped (--no-parquet)")
    else:
        try:
            started = time.perf_counter()
            counts = export.write_parquet(dataset, out_dir, progress=lambda message: print(f"  {message}"))
            manifest_path = export.write_manifest(out_dir, export.build_manifest(dataset, out_dir))
            report.add("Parquet", Status.PASS, f"{out_dir} ({counts['bills']:,} bills in {time.perf_counter() - started:.1f}s)")
        except ImportError as exc:
            report.add("Parquet", Status.FAIL, str(exc), "pip install pyarrow")
            return report.finish()
    print(f"  manifest: {manifest_path}")

    # ---- SQL Server
    if args.no_sql:
        report.add("SQL Server", Status.INFO, "skipped (--no-sql)")
        return report.finish()

    database = str(settings.require("sqlserver.database"))
    try:
        conn = db.connect(settings, database=database, autocommit=False)
    except Exception as exc:
        report.add("SQL Server", Status.FAIL, db.explain_db_error(exc),
                   "pip install pyodbc" if isinstance(exc, ImportError) else "Run python scripts/setup_db.py first.")
        return report.finish()

    try:
        existing = loader.row_counts(conn)
        if existing["customers"] or existing["bills"]:
            if not args.reload:
                report.add("SQL Server", Status.FAIL, f"the database already holds {existing['customers']:,} customers and {existing['bills']:,} bills",
                           "Add --reload to replace them.")
                return report.finish()
            loader.clear_data(conn)
            report.add("Clear old data", Status.INFO, f"removed {existing['customers']:,} customers and {existing['bills']:,} bills")

        last_printed = {"customers": 0, "bills": 0}

        def show(table: str, done: int, total: int, elapsed: float) -> None:
            if done == total or done - last_printed[table] >= 100_000:
                last_printed[table] = done
                print(f"  sql: {table} {done:>9,} / {total:,}   {done / max(elapsed, 1e-9):>9,.0f} rows/s")

        seconds = loader.load_dataset(conn, dataset, batch_size=args.batch_size, progress=show)
        report.add("Load SQL Server", Status.PASS, ", ".join(f"{step} {secs:.1f}s" for step, secs in seconds.items()))

        actual = loader.sql_checksums(conn)
        differences = {k: (expected[k], actual[k]) for k in expected if expected[k] != actual[k]}
        if differences:
            report.add("Checksums", Status.FAIL, f"SQL Server differs from memory: {differences}", "Run with --reload again; if it persists please send me this output.")
        else:
            report.add("Checksums", Status.PASS, f"{actual['bills']:,} bills; consumption, charges, payable amounts and status counts are identical")
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        report.add("SQL Server", Status.FAIL, db.explain_db_error(exc), "If the message names a constraint, please send me the full output.")
    finally:
        conn.close()

    if not report.has_failures:
        print("\nNext: python scripts/check_generated_data.py   (independent verification and statistics)")
    return report.finish()


if __name__ == "__main__":
    sys.exit(main())
