"""PySpark implementation of every analysis. It mirrors ``billing_app.analytics.reference_pandas`` step by step,
so ``scripts/check_analytics.py`` can compare the two engines table by table.

How the work is spread over Spark's parallelism (see also scripts/spark_demo.py):

* The bills Parquet is read as one DataFrame with one input partition per file; the Jalali year / month folders let
  Spark skip months a query does not need (partition pruning).
* The three small tables (regions, customers) are joined to the big one; regions is *broadcast*, so every executor gets
  its own copy and the 1.2 million bills are never shuffled for that join.
* Aggregations are ``groupBy`` operations: each partition computes partial results in parallel, then a shuffle combines
  them. The detector additionally uses window functions partitioned by customer.
* The joined DataFrame is cached once (it is reused by every analysis) and released at the end.
* Only small results (at most a few thousand rows) are collected to the driver.

All medians use SQL ``percentile`` (exact, not ``percentile_approx``) so the detector's thresholds behave exactly like
the pandas reference.
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from billing_app.analytics import spec
from billing_app.analytics.spec import AnalyticsResult, AnomalyParams


# ------------------------------------------------------------------ inputs
def load_inputs(spark: SparkSession, parquet_dir: Path) -> tuple[DataFrame, DataFrame, DataFrame]:
    """The three input DataFrames (lazy: nothing is read until an action runs)."""
    root = Path(parquet_dir)
    bills = spark.read.parquet(str(root / "bills"))
    columns = [*spec.BILL_INPUT_COLUMNS] + ([spec.LABEL_COLUMN] if spec.LABEL_COLUMN in bills.columns else [])
    bills = bills.select(*columns)
    customers = spark.read.parquet(str(root / "customers")).select(*spec.CUSTOMER_INPUT_COLUMNS)
    regions = spark.read.parquet(str(root / "regions")).select(*spec.REGION_INPUT_COLUMNS)
    return bills, customers, regions


def _prepare(bills: DataFrame, customers: DataFrame, regions: DataFrame, as_of: date) -> DataFrame:
    status = F.col("payment_status")
    zero = F.lit(0).cast("long")
    d = bills.join(customers, "customer_id", "inner").join(F.broadcast(regions), "region_id", "inner")
    as_of_date = F.to_date(F.lit(as_of.isoformat()))
    overdue = (status == "UNPAID") & (F.datediff(as_of_date, F.col("due_date")) >= 1)
    return (
        d.withColumn("days_past_due", F.datediff(as_of_date, F.col("due_date")))
        .withColumn("is_on_time", (status == "PAID_ON_TIME").cast("long"))
        .withColumn("is_late", (status == "PAID_LATE").cast("long"))
        .withColumn("is_unpaid", (status == "UNPAID").cast("long"))
        .withColumn("is_settled", (status == "SETTLED").cast("long"))
        .withColumn("payable_paid", F.when(status.isin(*spec.PAID_STATUSES), F.col("payable_amount")).otherwise(zero))
        .withColumn("payable_unpaid", F.when(status == "UNPAID", F.col("payable_amount")).otherwise(zero))
        .withColumn("is_overdue", overdue.cast("long"))
        .withColumn("payable_overdue", F.when(overdue, F.col("payable_amount")).otherwise(zero))
        .withColumn("is_residential", (F.col("category_code") == "RESIDENTIAL").cast("long"))
        .withColumn("over_pattern", (F.col("normalized_kwh_30") > F.col("consumption_pattern_kwh")).cast("long"))
    )


def _rows(df: DataFrame, columns: tuple[str, ...]) -> list[tuple]:
    return [tuple(row) for row in df.select(*columns).collect()]


def _count() -> "F.Column":
    return F.count(F.lit(1))


def _describe(spark: SparkSession, text: str | None) -> None:
    """Label the following Spark jobs in the Spark UI. Purely cosmetic, so it must never be able to fail an analysis."""
    try:
        spark.sparkContext.setJobDescription(text)
    except Exception:
        pass


# ------------------------------------------------------------------ table builders
def _monthly(d: DataFrame) -> list[tuple]:
    t = d.groupBy("jalali_year", "jalali_month").agg(
        _count().alias("bills"), F.sum("consumption_kwh").alias("total_kwh"), F.sum("total_amount").alias("total_billed"),
        F.sum("payable_paid").alias("collected_amount"), F.sum("payable_unpaid").alias("unpaid_amount"),
        F.sum("is_on_time").alias("paid_on_time_bills"), F.sum("is_late").alias("paid_late_bills"),
        F.sum("is_unpaid").alias("unpaid_bills"), F.sum("is_settled").alias("settled_bills"),
    ).withColumn("avg_kwh_per_bill", F.col("total_kwh") / F.col("bills"))
    return _rows(t.orderBy("jalali_year", "jalali_month"), (
        "jalali_year", "jalali_month", "bills", "total_kwh", "avg_kwh_per_bill", "total_billed", "collected_amount",
        "unpaid_amount", "paid_on_time_bills", "paid_late_bills", "unpaid_bills", "settled_bills",
    ))


def _category(d: DataFrame, customers: DataFrame) -> list[tuple]:
    per_category = customers.groupBy("category_code").agg(_count().alias("customers"))
    t = (
        d.groupBy("category_code").agg(
            _count().alias("bills"), F.sum("consumption_kwh").alias("total_kwh"), F.sum("total_amount").alias("total_billed"),
            F.sum("payable_unpaid").alias("unpaid_amount"), F.sum("is_unpaid").alias("unpaid_bills"),
        )
        .join(per_category, "category_code", "left")
        .withColumn("avg_kwh_per_bill", F.col("total_kwh") / F.col("bills"))
        .withColumn("unpaid_rate_pct", F.lit(100.0) * F.col("unpaid_bills") / F.col("bills"))
    )
    return _rows(t.orderBy("category_code"), spec.TABLE_COLUMNS["analytics_category"])


def _province(d: DataFrame, customers: DataFrame, regions: DataFrame) -> list[tuple]:
    keys = ["province_fa", "climate_zone"]
    per_province = customers.join(F.broadcast(regions.select("region_id", *keys)), "region_id").groupBy(*keys).agg(_count().alias("customers"))
    residential = d.where(F.col("is_residential") == 1).groupBy(*keys).agg(
        F.avg("normalized_kwh_30").alias("residential_avg_kwh_30d"), F.avg("over_pattern").alias("over")
    )
    t = (
        d.groupBy(*keys).agg(
            _count().alias("bills"), F.sum("consumption_kwh").alias("total_kwh"), F.sum("total_amount").alias("total_billed"),
            F.sum("payable_unpaid").alias("unpaid_amount"), F.sum("payable_overdue").alias("overdue_amount"),
        )
        .join(per_province, keys, "left")
        .join(residential, keys, "left")
        .withColumn("avg_kwh_per_bill", F.col("total_kwh") / F.col("bills"))
        .withColumn("pct_over_pattern", F.lit(100.0) * F.col("over"))
    )
    return _rows(t.orderBy("province_fa", "climate_zone"), spec.TABLE_COLUMNS["analytics_province"])


def _region(d: DataFrame, customers: DataFrame) -> list[tuple]:
    per_region = customers.groupBy("region_id").agg(_count().alias("customers"))
    t = (
        d.groupBy("region_id", "province_fa", "area_fa", "climate_zone").agg(
            _count().alias("bills"), F.sum("consumption_kwh").alias("total_kwh"), F.stddev("consumption_kwh").alias("stddev_kwh_per_bill"),
            F.expr("percentile(consumption_kwh, 0.5)").alias("median_kwh_per_bill"), F.max("consumption_kwh").alias("max_kwh_per_bill"),
            F.sum("total_amount").alias("total_billed"), F.sum("payable_unpaid").alias("unpaid_amount"),
        )
        .join(per_region, "region_id", "left")
        .withColumn("avg_kwh_per_bill", F.col("total_kwh") / F.col("bills"))
    )
    return _rows(t.orderBy("region_id"), spec.TABLE_COLUMNS["analytics_region"])


def _zone_monthly(d: DataFrame) -> list[tuple]:
    t = d.where(F.col("is_residential") == 1).groupBy("climate_zone", "jalali_year", "jalali_month").agg(
        _count().alias("bills"), F.avg("normalized_kwh_30").alias("avg_kwh_30d")
    )
    return _rows(t.orderBy("climate_zone", "jalali_year", "jalali_month"), spec.TABLE_COLUMNS["analytics_zone_monthly"])


def _top_customers(d: DataFrame, top_n: int) -> list[tuple]:
    t = (
        d.groupBy("customer_id").agg(
            F.sum("consumption_kwh").alias("total_kwh"), _count().alias("months"), F.sum("total_amount").alias("total_billed"),
            F.first("category_code").alias("category_code"), F.first("region_id").alias("region_id"),
        )
        .orderBy(F.col("total_kwh").desc(), F.col("customer_id").asc())
        .limit(top_n)
    )
    rows = _rows(t, ("customer_id", "category_code", "region_id", "total_kwh", "months", "total_billed"))
    return [(rank, cid, cat, region, kwh, kwh / months, billed) for rank, (cid, cat, region, kwh, months, billed) in enumerate(rows, start=1)]


def _top_debtors(d: DataFrame, top_n: int) -> list[tuple]:
    t = (
        d.where(F.col("is_overdue") == 1).groupBy("customer_id").agg(
            _count().alias("overdue_bills"), F.sum("payable_amount").alias("overdue_amount"),
            F.min(F.col("due_date").cast("date")).alias("oldest_due_date"), F.first("category_code").alias("category_code"),
        )
        .orderBy(F.col("overdue_amount").desc(), F.col("customer_id").asc())
        .limit(top_n)
    )
    rows = _rows(t, ("customer_id", "category_code", "overdue_bills", "overdue_amount", "oldest_due_date"))
    return [(rank, cid, cat, bills, amount, oldest) for rank, (cid, cat, bills, amount, oldest) in enumerate(rows, start=1)]


def _histogram(d: DataFrame) -> list[tuple]:
    last_bucket = spec.HISTOGRAM_LAST_START // spec.HISTOGRAM_WIDTH
    bucket = F.least(F.floor(F.col("normalized_kwh_30") / spec.HISTOGRAM_WIDTH), F.lit(last_bucket)) * spec.HISTOGRAM_WIDTH
    t = d.where(F.col("is_residential") == 1).groupBy(bucket.alias("bucket_start")).agg(_count().alias("bills"))
    return _rows(t, ("bucket_start", "bills"))


def _aging(d: DataFrame) -> list[tuple]:
    days = F.col("days_past_due")
    order = F.when(days <= 0, 0).when(days <= 30, 1).when(days <= 60, 2).when(days <= 90, 3).otherwise(4)
    t = d.where(F.col("is_unpaid") == 1).groupBy(order.alias("bucket_order")).agg(_count().alias("bills"), F.sum("payable_amount").alias("amount"))
    return _rows(t, ("bucket_order", "bills", "amount"))


# ------------------------------------------------------------------ anomaly detection
def detect_anomalies(d: DataFrame, params: AnomalyParams) -> list[tuple]:
    """Same algorithm as the pandas reference (see its module docstring): peer-adjusted level, robust z-scores, four rules."""
    w = params.shift_window
    by_time = Window.partitionBy("customer_id").orderBy("jalali_year", "jalali_month")
    whole = Window.partitionBy("customer_id")

    x = d.select(
        "customer_id", "category_code", "climate_zone", "jalali_year", "jalali_month", "consumption_kwh",
        F.col("normalized_kwh_30").cast("double").alias("nk"),
    )
    peer_keys = ["category_code", "climate_zone", "jalali_year", "jalali_month"]
    peer = x.groupBy(*peer_keys).agg(F.expr("percentile(nk, 0.5)").alias("peer_med"))
    x = x.join(peer, peer_keys, "inner").withColumn("lrel", F.log((F.col("nk") + 1.0) / (F.col("peer_med") + 1.0)))
    x = x.withColumn("idx", F.row_number().over(by_time)).withColumn("n", F.count(F.lit(1)).over(whole))

    customer = x.groupBy("customer_id").agg(F.expr("percentile(lrel, 0.5)").alias("base"), F.expr("percentile(nk, 0.5)").alias("typical"))
    x = x.join(customer, "customer_id").withColumn("resid", F.col("lrel") - F.col("base"))

    centre = x.groupBy("category_code").agg(F.expr("percentile(resid, 0.5)").alias("med_r"))
    x = x.join(centre, "category_code").withColumn("absdev", F.abs(F.col("resid") - F.col("med_r")))
    scale = x.groupBy("category_code").agg((F.expr("percentile(absdev, 0.5)") * F.lit(params.mad_scale)).alias("sigma"))
    x = x.join(scale, "category_code").withColumn(
        "z", F.when(F.col("sigma") > 0, (F.col("resid") - F.col("med_r")) / F.col("sigma")).otherwise(F.lit(0.0))
    )
    x = x.withColumn("lag_z", F.coalesce(F.lag("z", 1).over(by_time), F.lit(0.0)))
    x = x.withColumn("lead_z", F.coalesce(F.lead("z", 1).over(by_time), F.lit(0.0)))

    is_zero = (F.col("consumption_kwh") == 0) & (F.col("typical") > params.zero_min_typical_kwh)
    levels = x.groupBy("customer_id").agg(
        F.expr(f"percentile(CASE WHEN idx > n - {w} THEN lrel END, 0.5)").alias("last_level"),
        F.expr(f"percentile(CASE WHEN idx <= {w} THEN lrel END, 0.5)").alias("first_level"),
        F.expr(f"percentile(CASE WHEN idx > n - {w} THEN nk END, 0.5)").alias("last_kwh"),
        F.expr(f"percentile(CASE WHEN idx <= {w} THEN nk END, 0.5)").alias("first_kwh"),
        F.max(F.when(is_zero, 1).otherwise(0)).alias("has_zero"),
    )
    x = x.join(levels, "customer_id")
    x = x.withColumn(
        "z_shift", F.when(F.col("sigma") > 0, (F.col("last_level") - F.col("first_level")) / F.col("sigma")).otherwise(F.lit(0.0))
    )
    x = x.withColumn("expected", (F.col("peer_med") + 1.0) * F.exp(F.col("base")) - 1.0)
    x = x.withColumn("deviation", (F.col("nk") + 1.0) / (F.col("expected") + 1.0))

    is_last = F.col("idx") > F.col("n") - w
    eligible = (F.col("n") >= 2 * w) & (F.col("has_zero") == 0)
    zero_rule = is_zero
    spike_rule = (
        (F.col("z") >= params.z_spike) & (F.col("nk") >= params.min_kwh)
        & (F.col("lag_z") < params.z_neighbour) & (F.col("lead_z") < params.z_neighbour)
    )
    up_rule = eligible & (F.col("z_shift") >= params.z_shift) & (F.col("last_kwh") >= params.min_kwh) & is_last
    down_rule = eligible & (F.col("z_shift") <= -params.z_shift) & (F.col("first_kwh") >= params.min_kwh) & is_last

    def piece(condition, rule: str, score) -> DataFrame:
        return x.where(condition).select(
            "customer_id", "jalali_year", "jalali_month", F.lit(rule).alias("rule"),
            F.col("consumption_kwh").cast("long").alias("consumption_kwh"),
            F.col("expected").alias("expected_kwh"), F.col("deviation").alias("deviation_ratio"), score.alias("score"),
        )

    flagged = (
        piece(zero_rule, "ZERO", F.col("z"))
        .unionByName(piece(spike_rule, "SPIKE", F.col("z")))
        .unionByName(piece(up_rule, "LEVEL_UP", F.col("z_shift")))
        .unionByName(piece(down_rule, "LEVEL_DOWN", F.col("z_shift")))
    )
    return _rows(flagged.orderBy("customer_id", "jalali_year", "jalali_month", "rule"), spec.TABLE_COLUMNS["analytics_anomalies"])


# ------------------------------------------------------------------ the engine
def run_spark(spark: SparkSession, bills: DataFrame, customers: DataFrame, regions: DataFrame, as_of: date,
              params: AnomalyParams | None = None, top_n: int = spec.TOP_N, cache: bool = True) -> AnalyticsResult:
    params = params or AnomalyParams()
    started = time.perf_counter()
    timings: dict[str, float] = {}

    @contextmanager
    def step(name: str):
        """Label the Spark jobs of this step in the Spark UI (http://localhost:4040) and time it."""
        _describe(spark, f"analytics: {name}")
        t0 = time.perf_counter()
        yield
        timings[name] = time.perf_counter() - t0

    d = _prepare(bills, customers, regions, as_of)
    if cache:
        d = d.cache()
    with step("base aggregates (also loads and caches the data)"):
        res = F.col("is_residential") == 1
        row = d.agg(
            _count().alias("bills"), F.sum("consumption_kwh").alias("total_kwh"), F.sum("total_amount").alias("total_billed"),
            F.sum("payable_amount").alias("total_payable"), F.sum("payable_paid").alias("collected_amount"),
            F.sum("payable_unpaid").alias("unpaid_amount"), F.sum("payable_overdue").alias("overdue_amount"),
            F.sum("is_overdue").alias("overdue_bills"), F.sum("is_on_time").alias("paid_on_time_bills"), F.sum("is_late").alias("paid_late_bills"),
            F.sum("is_residential").alias("residential_bills"),
            F.sum(F.when(res, F.col("over_pattern")).otherwise(0)).alias("residential_over_pattern_bills"),
            F.sum(F.when(res, F.col("normalized_kwh_30")).otherwise(0)).alias("residential_normalized_sum"),
        ).first().asDict()
        customers_total = customers.count()

    core: dict[str, list[tuple]] = {}
    with step("monthly"):
        core["analytics_monthly"] = _monthly(d)
    with step("category"):
        core["analytics_category"] = _category(d, customers)
    with step("province"):
        core["analytics_province"] = _province(d, customers, regions)
    with step("region"):
        core["analytics_region"] = _region(d, customers)
    with step("climate zone x month"):
        core["analytics_zone_monthly"] = _zone_monthly(d)
    with step("top customers"):
        core["analytics_top_customers"] = _top_customers(d, top_n)
    with step("unpaid bills: top debtors"):
        core["analytics_top_debtors"] = _top_debtors(d, top_n)
    with step("unpaid bills: aging"):
        core["aging_raw"] = _aging(d)
    with step("consumption histogram"):
        core["histogram_raw"] = _histogram(d)
    with step("anomaly detection"):
        core["analytics_anomalies"] = detect_anomalies(d, params)

    labels = None
    if spec.LABEL_COLUMN in d.columns:
        with step("anomaly ground truth"):
            labels = _rows(d.where(F.col(spec.LABEL_COLUMN).isNotNull()), ("customer_id", "jalali_year", "jalali_month", spec.LABEL_COLUMN))

    meta = {
        "bills_read": int(row["bills"]), "customers_read": customers_total, "seconds": time.perf_counter() - started,
        "timings": timings, "spark_version": spark.version,
        "default_parallelism": spark.sparkContext.defaultParallelism,
        "shuffle_partitions": int(spark.conf.get("spark.sql.shuffle.partitions")),
    }
    if cache:
        d.unpersist()
    _describe(spark, None)
    return spec.assemble_result("spark", core, row, customers_total, labels, meta)
