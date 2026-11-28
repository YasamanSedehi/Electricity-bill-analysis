"""Phase 2: create (or update) the SQL Server database, schema and reference data.

Safe to run repeatedly: tables are only created when missing and the reference data is synced from
config/tariff.json and config/regions.json.

    python scripts/setup_db.py            # create / update
    python scripts/setup_db.py --reset    # drop all tables first (DESTROYS ALL DATA), then rebuild
"""
import _bootstrap  # noqa: F401

import argparse
import sys

from billing_app.config import load_settings
from billing_app.db import connection as db
from billing_app.db import schema, seed
from billing_app.domain.regions import load_regions
from billing_app.domain.tariff import load_tariff
from billing_app.utils.smoke import Report, Status


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reset", action="store_true", help="drop all project tables first (DESTROYS ALL DATA)")
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation with --reset")
    args = parser.parse_args()

    report = Report("Phase 2 - database setup")
    settings = load_settings()
    database = str(settings.require("sqlserver.database"))

    try:
        tariff = load_tariff()
        regions = load_regions()
        report.add("Config files", Status.PASS, f"{len(tariff.categories)} categories, {len(regions)} electricity areas")
    except Exception as exc:  # config problems are reported with their own clear messages
        report.add("Config files", Status.FAIL, str(exc), "Fix config/tariff.json or config/regions.json.")
        return report.finish()

    if args.reset and not args.yes:
        answer = input(f"--reset will DELETE ALL DATA in database '{database}'. Type the database name to continue: ")
        if answer.strip() != database:
            print("Cancelled.")
            return 1

    try:
        with db.connection(settings, database="master", autocommit=True) as master:
            schema.create_database(master, database)
        report.add("Database", Status.PASS, f"'{database}' exists (recovery model SIMPLE)")
    except Exception as exc:
        report.add("Database", Status.FAIL, db.explain_db_error(exc),
                   "Run scripts/smoke_02_sqlserver.py first; your SQL login needs permission to create databases.")
        return report.finish()

    try:
        with db.connection(settings, database=database, autocommit=True) as conn:
            if args.reset:
                dropped = schema.drop_tables(conn, database)
                report.add("Reset", Status.WARN, f"dropped all tables ({dropped} statements)")
            batches = schema.create_schema(conn, database)
            report.add("Schema", Status.PASS, f"tables, constraints and indexes ready ({batches} batches)")
        with db.connection(settings, database=database, autocommit=False) as conn:
            counts = seed.seed_reference_data(conn, tariff, regions)
            report.add("Reference data", Status.PASS, ", ".join(f"{name}={n}" for name, n in counts.items()))
        with db.connection(settings, database=database, autocommit=True) as conn:
            print("\nTable row counts:")
            for table, rows in schema.table_row_counts(conn).items():
                print(f"  {table:<20} {'missing' if rows is None else f'{rows:,}'}")
    except Exception as exc:
        report.add("Schema / seed", Status.FAIL, db.explain_db_error(exc), "See the message above; nothing was half-applied for the seed step.")
        return report.finish()

    print("\nNext: python scripts/check_db_schema.py   (verifies the constraints really reject bad data)")
    return report.finish()


if __name__ == "__main__":
    sys.exit(main())
