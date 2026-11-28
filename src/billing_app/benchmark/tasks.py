"""The benchmark tasks, each written once for pandas and once for Spark.

Rules that keep the comparison fair (details in docs/phase5_design.md):

* Every task starts from the Parquet files and ends with a small result in Python. Reading is part of the job.
* pandas reads only the columns the task needs (``columns=[...]``), exactly as a careful pandas user would, so it is not
  handicapped by loading everything first. Spark does the same automatically (column pruning).
* The two versions return the same *normalised* result (a list of plain tuples), and the orchestrator checks that
  they agree. A faster engine that gives a different answer would not be faster at the same job.
* ``scan`` sums two columns instead of counting rows, because ``count()`` on Parquet can be answered from file
  footers alone and would measure nothing.

The pandas and Spark imports are inside the functions so this module imports on a machine that has only one of them.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from billing_app.analytics import spec
from billing_app.benchmark.results import TASKS  # noqa: F401  (re-exported: the canonical task order)

TOP_N = 100


# ================================================================================================ pandas
def _pd_bills(root: Path, columns: list[str]):
    import pandas as pd

    frame = pd.read_parquet(root / "bills", columns=columns, engine="pyarrow")
    for column in ("jalali_year", "jalali_month"):  # hive partition columns can arrive as categories
        if column in frame.columns:
            frame[column] = frame[column].astype(str).astype("int64")
    return frame


def pandas_task(task: str, parquet_dir: Path, as_of: date) -> list[tuple]:
    import pandas as pd

    root = Path(parquet_dir)
    if task == "scan":
        b = _pd_bills(root, ["consumption_kwh", "total_amount"])
        return spec.clean_rows([(len(b), b["consumption_kwh"].sum(), b["total_amount"].sum())])

    if task == "monthly":
        b = _pd_bills(root, ["jalali_year", "jalali_month", "consumption_kwh", "total_amount"])
        t = b.groupby(["jalali_year", "jalali_month"], sort=True).agg(
            bills=("consumption_kwh", "size"), kwh=("consumption_kwh", "sum"), avg=("consumption_kwh", "mean"),
            billed=("total_amount", "sum"),
        ).reset_index()
        return spec.clean_rows(t.itertuples(index=False, name=None))

    if task == "province":
        b = _pd_bills(root, ["customer_id", "consumption_kwh", "total_amount"])
        customers = pd.read_parquet(root / "customers", columns=["customer_id", "region_id"], engine="pyarrow")
        regions = pd.read_parquet(root / "regions", columns=["region_id", "province_fa"], engine="pyarrow")
        d = b.merge(customers, on="customer_id").merge(regions, on="region_id")
        t = d.groupby("province_fa", sort=True).agg(
            bills=("consumption_kwh", "size"), kwh=("consumption_kwh", "sum"), avg=("consumption_kwh", "mean"),
            sd=("consumption_kwh", "std"), billed=("total_amount", "sum"),
        ).reset_index()
        return spec.clean_rows(t.itertuples(index=False, name=None))

    if task == "top_customers":
        b = _pd_bills(root, ["customer_id", "consumption_kwh", "total_amount"])
        t = b.groupby("customer_id", sort=False).agg(kwh=("consumption_kwh", "sum"), billed=("total_amount", "sum")).reset_index()
        t = t.sort_values(["kwh", "customer_id"], ascending=[False, True], kind="stable").head(TOP_N)
        return spec.clean_rows(t.itertuples(index=False, name=None))

    if task == "full_analytics":
        from billing_app.analytics import reference_pandas as ref

        bills, customers, regions = ref.load_inputs(root)
        result = ref.run_pandas(bills, customers, regions, as_of)
        return _kpi_rows(result)

    raise ValueError(f"unknown benchmark task {task!r}")


# ================================================================================================ Spark
def spark_task(spark, task: str, parquet_dir: Path, as_of: date) -> list[tuple]:
    from pyspark.sql import functions as F

    root = Path(parquet_dir)
    bills = spark.read.parquet(str(root / "bills"))

    if task == "scan":
        row = bills.agg(F.count(F.lit(1)), F.sum("consumption_kwh"), F.sum("total_amount")).first()
        return spec.clean_rows([tuple(row)])

    if task == "monthly":
        t = (bills.groupBy("jalali_year", "jalali_month")
             .agg(F.count(F.lit(1)).alias("bills"), F.sum("consumption_kwh").alias("kwh"),
                  F.avg("consumption_kwh").alias("avg"), F.sum("total_amount").alias("billed"))
             .orderBy("jalali_year", "jalali_month"))
        return spec.clean_rows(tuple(r) for r in t.collect())

    if task == "province":
        customers = spark.read.parquet(str(root / "customers")).select("customer_id", "region_id")
        regions = spark.read.parquet(str(root / "regions")).select("region_id", "province_fa")
        d = bills.select("customer_id", "consumption_kwh", "total_amount").join(customers, "customer_id").join(F.broadcast(regions), "region_id")
        t = (d.groupBy("province_fa")
             .agg(F.count(F.lit(1)).alias("bills"), F.sum("consumption_kwh").alias("kwh"), F.avg("consumption_kwh").alias("avg"),
                  F.stddev("consumption_kwh").alias("sd"), F.sum("total_amount").alias("billed"))
             .orderBy("province_fa"))
        return spec.clean_rows(tuple(r) for r in t.collect())

    if task == "top_customers":
        t = (bills.groupBy("customer_id")
             .agg(F.sum("consumption_kwh").alias("kwh"), F.sum("total_amount").alias("billed"))
             .orderBy(F.desc("kwh"), F.asc("customer_id")).limit(TOP_N))
        return spec.clean_rows(tuple(r) for r in t.collect())

    if task == "full_analytics":
        from billing_app.spark import analytics_spark as sp

        b, c, r = sp.load_inputs(spark, root)
        result = sp.run_spark(spark, b, c, r, as_of, top_n=spec.TOP_N, cache=True)
        return _kpi_rows(result)

    raise ValueError(f"unknown benchmark task {task!r}")


def _kpi_rows(result) -> list[tuple]:
    """The headline numbers of a full analytics run: small, and every one of them must agree between the engines."""
    return spec.clean_rows(sorted((key, float(value)) for key, (value, _unit) in result.kpis.items()))
