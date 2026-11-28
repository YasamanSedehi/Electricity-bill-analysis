"""Phase 1, check 1: can Spark start and do real work on this machine?

Starts a local SparkSession, aggregates 2 million generated rows, writes and
re-reads partitioned Parquet (this is what fails when winutils is missing on
Windows), runs a Python UDF (tests the Python worker) and a Spark->pandas
conversion (tests Arrow).

    python scripts/smoke_01_spark.py [--hold SECONDS]

--hold keeps the session alive so you can open the Spark UI (shown in the output) in a browser.
"""
import _bootstrap  # noqa: F401

import argparse
import shutil
import sys
import time

from billing_app.config import load_settings
from billing_app.utils import env
from billing_app.utils.smoke import Report, Status, Timer, short_error

START_HINT = (
    "Common causes: Java missing or not 17/21 (run smoke_00), JAVA_HOME wrong, project/temp path with\n"
    "non-ASCII characters or spaces, or a firewall prompt blocking java.exe/python.exe on loopback (allow it)."
)
PARQUET_HINT = (
    "On Windows this almost always means winutils.exe / hadoop.dll are missing or do not match the\n"
    "Hadoop version bundled with PySpark (see smoke_00). Copy them to vendor/hadoop/bin/."
)
UDF_HINT = (
    "The Python worker could not start. Check that PYSPARK_PYTHON points at this venv's python.exe,\n"
    "allow python.exe in the firewall, and avoid non-ASCII/space paths. DataFrame code without\n"
    "Python UDFs may still work, so this is only a warning."
)


def attempt(report, name, func, fail_status=Status.FAIL, hint="", detail_fn=None):
    timer = Timer()
    try:
        with timer:
            value = func()
    except Exception as exc:  # noqa: BLE001 - we want to report anything
        report.add(name, fail_status, short_error(exc), hint)
        return False, None
    detail = detail_fn(value, timer.seconds) if detail_fn else f"{timer.seconds:.1f}s"
    report.add(name, Status.PASS, detail)
    return True, value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--hold", type=int, default=0, help="keep the session open this many seconds")
    args = parser.parse_args()

    report = Report("Phase 1 - Spark check")
    settings = load_settings()

    java = env.find_java()
    if not java.found:
        report.add("Java", Status.FAIL, "not found", "Run scripts/smoke_00_environment.py first.")
        return report.finish()
    try:
        import pyspark  # noqa: F401
    except ImportError:
        report.add("PySpark", Status.FAIL, "not installed", "pip install -r requirements.txt")
        return report.finish()

    from pyspark.sql import functions as F
    from pyspark.sql.types import LongType

    from billing_app.spark.session import describe_session, get_spark, stop_spark

    spark = None
    smoke_dir = settings.path("paths.smoke_dir") / "spark_parquet"
    try:
        ok, spark = attempt(
            report,
            "Start SparkSession",
            lambda: get_spark(settings, app_name="Phase1Smoke"),
            hint=START_HINT,
            detail_fn=lambda _v, s: f"{s:.1f}s cold start (JVM launch + context creation)",
        )
        if not ok:
            return report.finish()

        info = describe_session(spark)
        report.add(
            "Spark runtime",
            Status.INFO,
            f"Spark {info['spark_version']}, Java {info['java_version']}, master {info['master']}, "
            f"default parallelism {info['default_parallelism']}, shuffle partitions {info['shuffle_partitions']}",
        )
        report.add("Spark UI", Status.INFO, f"{info['ui_url']} (local web page, works offline; use --hold to keep it open)")

        total_rows = 2_000_000

        def aggregate():
            df = (
                spark.range(total_rows)
                .withColumn("region", (F.col("id") % 31).cast("int"))
                .withColumn("kwh", (F.col("id") % 500 + 50).cast("int"))
            )
            rows = df.groupBy("region").agg(F.count("*").alias("n"), F.avg("kwh").alias("avg_kwh")).collect()
            if len(rows) != 31 or sum(r["n"] for r in rows) != total_rows:
                raise AssertionError("aggregation returned unexpected results")
            return df

        ok, df = attempt(
            report,
            "DataFrame aggregation (2M rows, 31 groups)",
            aggregate,
            detail_fn=lambda _v, s: f"{s:.1f}s (first job: includes code warm-up)",
        )

        if ok:
            def parquet_roundtrip():
                shutil.rmtree(smoke_dir, ignore_errors=True)
                sample = df.limit(200_000)
                sample.write.mode("overwrite").partitionBy("region").parquet(smoke_dir.as_uri())
                back = spark.read.parquet(smoke_dir.as_uri())
                count = back.count()
                if count != 200_000:
                    raise AssertionError(f"read back {count} rows, expected 200000")
                return back.rdd.getNumPartitions()

            attempt(
                report,
                "Partitioned Parquet write + read-back",
                parquet_roundtrip,
                hint=PARQUET_HINT,
                detail_fn=lambda parts, s: f"{s:.1f}s, 200,000 rows, read back in {parts} Spark partitions",
            )

        def python_udf():
            double = F.udf(lambda x: x * 2, LongType())
            values = sorted(r["d"] for r in spark.range(5).select(double("id").alias("d")).collect())
            if values != [0, 2, 4, 6, 8]:
                raise AssertionError(f"unexpected UDF output {values}")

        attempt(report, "Python UDF (Python worker)", python_udf, fail_status=Status.WARN, hint=UDF_HINT)

        def to_pandas():
            pdf = spark.range(1000).withColumn("x", F.col("id") * 2).toPandas()
            if len(pdf) != 1000:
                raise AssertionError("wrong row count")
            return pdf

        attempt(
            report,
            "Spark -> pandas conversion (Arrow)",
            to_pandas,
            fail_status=Status.WARN,
            hint="Check that pyarrow is installed (pip install pyarrow).",
        )

        if args.hold:
            print(f"Holding the session for {args.hold}s - open {info['ui_url']} now ...")
            time.sleep(args.hold)
    finally:
        stop_spark(spark)
        shutil.rmtree(smoke_dir, ignore_errors=True)

    code = report.finish()
    if code == 0:
        print("Next: python scripts/smoke_02_sqlserver.py")
    return code


if __name__ == "__main__":
    sys.exit(main())
