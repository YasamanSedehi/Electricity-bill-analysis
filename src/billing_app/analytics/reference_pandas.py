"""pandas implementation of every analysis: the reference that the Spark results are checked against.

It is also the "traditional" side of the Pandas-vs-Spark comparison in Phase 5, and a fallback engine for
``scripts/run_analytics.py --engine pandas``. The logic mirrors ``billing_app.spark.analytics_spark`` step by step.

The anomaly detector (all medians are exact, so Spark and pandas agree):

1. Season / peer adjustment. For every (category, climate zone, month) the peer median of the 30-day consumption is
   computed; a bill's level is ``lrel = ln((kWh + 1) / (peer median + 1))``. This removes the season and the category's
   scale, so a hot summer month is not an anomaly.
2. Customer baseline: the median ``lrel`` of the customer's own bills; residual = lrel - baseline.
3. Noise scale per category: 1.4826 x median absolute deviation of the residuals (robust, not fooled by the outliers
   it is looking for); z = (residual - median) / sigma.
4. Rules
   ZERO        zero consumption for a customer who normally consumes more than a few kWh
   SPIKE       z >= z_spike, and the previous and next bill are both below z_neighbour (an isolated one-off)
   LEVEL_UP / LEVEL_DOWN   the median level of the last 3 bills differs from that of the first 3 by >= z_shift sigmas
               (sustained change; evidence rows are the last 3 bills; skipped for customers with a ZERO flag)
"""
from __future__ import annotations

import time
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from billing_app.analytics import spec
from billing_app.analytics.spec import AnalyticsResult, AnomalyParams


# ------------------------------------------------------------------ inputs
def load_inputs(parquet_dir: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Read bills, customers and regions from the Parquet directory written by generate_data.py."""
    import pyarrow.dataset as ds

    root = Path(parquet_dir)
    names = ds.dataset(str(root / "bills"), format="parquet", partitioning="hive").schema.names
    columns = [*spec.BILL_INPUT_COLUMNS] + ([spec.LABEL_COLUMN] if spec.LABEL_COLUMN in names else [])
    bills = pd.read_parquet(root / "bills", columns=columns, engine="pyarrow")
    customers = pd.read_parquet(root / "customers", columns=list(spec.CUSTOMER_INPUT_COLUMNS), engine="pyarrow")
    regions = pd.read_parquet(root / "regions", columns=list(spec.REGION_INPUT_COLUMNS), engine="pyarrow")
    return bills, customers, regions


def frames_from_dataset(dataset) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """The same three inputs from an in-memory generated Dataset (used by the tests and the benchmark)."""
    bills = pd.DataFrame({name: dataset.bills[name] for name in spec.BILL_INPUT_COLUMNS})
    bills[spec.LABEL_COLUMN] = dataset.bill_extras["anomaly_type"]
    customers = pd.DataFrame({name: dataset.customers[name] for name in spec.CUSTOMER_INPUT_COLUMNS})
    regions = pd.DataFrame(
        {
            "region_id": [r.region_id for r in dataset.regions],
            "province_fa": [r.province_fa for r in dataset.regions],
            "area_fa": [r.area_fa for r in dataset.regions],
            "climate_zone": [r.climate_zone for r in dataset.regions],
            "consumption_pattern_kwh": [r.consumption_pattern_kwh for r in dataset.regions],
        }
    )
    return bills, customers, regions


def _prepare(bills: pd.DataFrame, customers: pd.DataFrame, regions: pd.DataFrame, as_of: date) -> pd.DataFrame:
    keep = [c for c in (*spec.BILL_INPUT_COLUMNS, spec.LABEL_COLUMN) if c in bills.columns]
    d = (
        bills[keep]
        .merge(customers[list(spec.CUSTOMER_INPUT_COLUMNS)], on="customer_id", how="inner")
        .merge(regions[list(spec.REGION_INPUT_COLUMNS)], on="region_id", how="inner")
    )
    for column in ("jalali_year", "jalali_month"):  # hive partition columns can arrive as categories
        d[column] = d[column].astype(str).astype("int64")
    d = d.sort_values(["customer_id", "jalali_year", "jalali_month"], kind="stable").reset_index(drop=True)

    due = pd.to_datetime(d["due_date"])
    d["due"] = due
    d["days_past_due"] = (pd.Timestamp(as_of) - due).dt.days
    status = d["payment_status"]
    d["is_on_time"] = (status == "PAID_ON_TIME").astype("int64")
    d["is_late"] = (status == "PAID_LATE").astype("int64")
    d["is_unpaid"] = (status == "UNPAID").astype("int64")
    d["is_settled"] = (status == "SETTLED").astype("int64")
    d["payable_paid"] = d["payable_amount"].where(status.isin(spec.PAID_STATUSES), 0)
    d["payable_unpaid"] = d["payable_amount"].where(status == "UNPAID", 0)
    overdue = (status == "UNPAID") & (d["days_past_due"] >= 1)
    d["is_overdue"] = overdue.astype("int64")
    d["payable_overdue"] = d["payable_amount"].where(overdue, 0)
    d["is_residential"] = d["category_code"] == "RESIDENTIAL"
    d["over_pattern"] = (d["normalized_kwh_30"] > d["consumption_pattern_kwh"]).astype("int64")
    return d


# ------------------------------------------------------------------ table builders
def _rows(frame: pd.DataFrame, columns: tuple[str, ...]) -> list[tuple]:
    return list(frame[list(columns)].itertuples(index=False, name=None))


def _monthly(d: pd.DataFrame) -> pd.DataFrame:
    t = d.groupby(["jalali_year", "jalali_month"], sort=True).agg(
        bills=("customer_id", "size"), total_kwh=("consumption_kwh", "sum"), total_billed=("total_amount", "sum"),
        collected_amount=("payable_paid", "sum"), unpaid_amount=("payable_unpaid", "sum"),
        paid_on_time_bills=("is_on_time", "sum"), paid_late_bills=("is_late", "sum"),
        unpaid_bills=("is_unpaid", "sum"), settled_bills=("is_settled", "sum"),
    ).reset_index()
    t["avg_kwh_per_bill"] = t["total_kwh"] / t["bills"]
    return t


def _category(d: pd.DataFrame, customers: pd.DataFrame) -> pd.DataFrame:
    t = d.groupby("category_code", sort=True).agg(
        bills=("customer_id", "size"), total_kwh=("consumption_kwh", "sum"), total_billed=("total_amount", "sum"),
        unpaid_amount=("payable_unpaid", "sum"), unpaid_bills=("is_unpaid", "sum"),
    ).reset_index()
    t["customers"] = t["category_code"].map(customers.groupby("category_code").size())
    t["avg_kwh_per_bill"] = t["total_kwh"] / t["bills"]
    t["unpaid_rate_pct"] = 100.0 * t["unpaid_bills"] / t["bills"]
    return t


def _province(d: pd.DataFrame, customers: pd.DataFrame, regions: pd.DataFrame) -> pd.DataFrame:
    keys = ["province_fa", "climate_zone"]
    t = d.groupby(keys, sort=True).agg(
        bills=("customer_id", "size"), total_kwh=("consumption_kwh", "sum"), total_billed=("total_amount", "sum"),
        unpaid_amount=("payable_unpaid", "sum"), overdue_amount=("payable_overdue", "sum"),
    ).reset_index()
    resi = d[d["is_residential"]].groupby(keys, sort=True).agg(
        residential_avg_kwh_30d=("normalized_kwh_30", "mean"), over=("over_pattern", "mean")
    ).reset_index()
    resi["pct_over_pattern"] = 100.0 * resi["over"]
    cust = customers.merge(regions[["region_id", "province_fa", "climate_zone"]], on="region_id").groupby(keys).size().rename("customers").reset_index()
    t = t.merge(cust, on=keys, how="left").merge(resi[[*keys, "residential_avg_kwh_30d", "pct_over_pattern"]], on=keys, how="left")
    t["avg_kwh_per_bill"] = t["total_kwh"] / t["bills"]
    return t


def _region(d: pd.DataFrame, customers: pd.DataFrame) -> pd.DataFrame:
    keys = ["region_id", "province_fa", "area_fa", "climate_zone"]
    t = d.groupby(keys, sort=True).agg(
        bills=("customer_id", "size"), total_kwh=("consumption_kwh", "sum"), stddev_kwh_per_bill=("consumption_kwh", "std"),
        median_kwh_per_bill=("consumption_kwh", "median"), max_kwh_per_bill=("consumption_kwh", "max"),
        total_billed=("total_amount", "sum"), unpaid_amount=("payable_unpaid", "sum"),
    ).reset_index()
    t["customers"] = t["region_id"].map(customers.groupby("region_id").size())
    t["avg_kwh_per_bill"] = t["total_kwh"] / t["bills"]
    return t


def _zone_monthly(d: pd.DataFrame) -> pd.DataFrame:
    return d[d["is_residential"]].groupby(["climate_zone", "jalali_year", "jalali_month"], sort=True).agg(
        bills=("customer_id", "size"), avg_kwh_30d=("normalized_kwh_30", "mean")
    ).reset_index()


def _top_customers(d: pd.DataFrame, top_n: int) -> pd.DataFrame:
    t = d.groupby("customer_id", sort=True).agg(
        total_kwh=("consumption_kwh", "sum"), months=("consumption_kwh", "size"), total_billed=("total_amount", "sum"),
        category_code=("category_code", "first"), region_id=("region_id", "first"),
    ).reset_index()
    t = t.sort_values(["total_kwh", "customer_id"], ascending=[False, True], kind="stable").head(top_n).reset_index(drop=True)
    t["rank_no"] = np.arange(1, len(t) + 1)
    t["avg_monthly_kwh"] = t["total_kwh"] / t["months"]
    return t


def _top_debtors(d: pd.DataFrame, top_n: int) -> pd.DataFrame:
    overdue = d[d["is_overdue"] == 1]
    t = overdue.groupby("customer_id", sort=True).agg(
        overdue_bills=("customer_id", "size"), overdue_amount=("payable_amount", "sum"), oldest_due_date=("due", "min"),
        category_code=("category_code", "first"),
    ).reset_index()
    t = t.sort_values(["overdue_amount", "customer_id"], ascending=[False, True], kind="stable").head(top_n).reset_index(drop=True)
    t["rank_no"] = np.arange(1, len(t) + 1)
    t["oldest_due_date"] = t["oldest_due_date"].dt.date
    return t


def _histogram(d: pd.DataFrame) -> list[tuple]:
    nk = d.loc[d["is_residential"], "normalized_kwh_30"]
    start = (nk // spec.HISTOGRAM_WIDTH).clip(upper=spec.HISTOGRAM_LAST_START // spec.HISTOGRAM_WIDTH) * spec.HISTOGRAM_WIDTH
    return [(int(k), int(v)) for k, v in start.value_counts().items()]


def _aging(d: pd.DataFrame) -> list[tuple]:
    unpaid = d[d["is_unpaid"] == 1]
    days = unpaid["days_past_due"]
    order = np.select([days <= 0, days <= 30, days <= 60, days <= 90], [0, 1, 2, 3], default=4)
    t = unpaid.assign(order=order).groupby("order").agg(bills=("customer_id", "size"), amount=("payable_amount", "sum")).reset_index()
    return [(int(r.order), int(r.bills), int(r.amount)) for r in t.itertuples(index=False)]


# ------------------------------------------------------------------ anomaly detection
def detect_anomalies(d: pd.DataFrame, params: AnomalyParams) -> list[tuple]:
    """Rows of analytics_anomalies: (customer_id, year, month, rule, kwh, expected_kwh, deviation_ratio, score)."""
    w = params.shift_window
    x = d[["customer_id", "category_code", "climate_zone", "jalali_year", "jalali_month", "consumption_kwh", "normalized_kwh_30"]].copy()
    nk = x["normalized_kwh_30"].astype("float64")
    x["nk"] = nk
    x["peer_med"] = nk.groupby([x["category_code"], x["climate_zone"], x["jalali_year"], x["jalali_month"]]).transform("median")
    x["lrel"] = np.log((nk + 1.0) / (x["peer_med"] + 1.0))
    g = x.groupby("customer_id", sort=False)
    x["idx"] = g.cumcount() + 1
    x["n"] = g["idx"].transform("size")
    x["base"] = g["lrel"].transform("median")
    x["typical"] = g["nk"].transform("median")
    x["resid"] = x["lrel"] - x["base"]
    med_r = x.groupby("category_code")["resid"].transform("median")
    x["absdev"] = (x["resid"] - med_r).abs()
    sigma = params.mad_scale * x.groupby("category_code")["absdev"].transform("median")
    x["z"] = np.where(sigma > 0, (x["resid"] - med_r) / sigma, 0.0)
    g = x.groupby("customer_id", sort=False)
    lag, lead = g["z"].shift(1).fillna(0.0), g["z"].shift(-1).fillna(0.0)

    zero = (x["consumption_kwh"] == 0) & (x["typical"] > params.zero_min_typical_kwh)
    spike = (x["z"] >= params.z_spike) & (x["nk"] >= params.min_kwh) & (lag < params.z_neighbour) & (lead < params.z_neighbour)

    is_last, is_first = x["idx"] > x["n"] - w, x["idx"] <= w
    by_customer = x["customer_id"]
    last_level = x["lrel"].where(is_last).groupby(by_customer).transform("median")
    first_level = x["lrel"].where(is_first).groupby(by_customer).transform("median")
    last_kwh = x["nk"].where(is_last).groupby(by_customer).transform("median")
    first_kwh = x["nk"].where(is_first).groupby(by_customer).transform("median")
    has_zero = zero.astype("int64").groupby(by_customer).transform("max") == 1
    z_shift = np.where(sigma > 0, (last_level - first_level) / sigma, 0.0)
    eligible = (x["n"] >= 2 * w) & ~has_zero
    level_up = eligible & (z_shift >= params.z_shift) & (last_kwh >= params.min_kwh)
    level_down = eligible & (z_shift <= -params.z_shift) & (first_kwh >= params.min_kwh)

    expected = (x["peer_med"] + 1.0) * np.exp(x["base"]) - 1.0
    deviation = (x["nk"] + 1.0) / (expected + 1.0)
    pieces = []
    for rule, mask, score in (
        ("ZERO", zero, x["z"]), ("SPIKE", spike, x["z"]),
        ("LEVEL_UP", level_up & is_last, pd.Series(z_shift, index=x.index)),
        ("LEVEL_DOWN", level_down & is_last, pd.Series(z_shift, index=x.index)),
    ):
        part = pd.DataFrame({
            "customer_id": x.loc[mask, "customer_id"], "jalali_year": x.loc[mask, "jalali_year"], "jalali_month": x.loc[mask, "jalali_month"],
            "rule": rule, "consumption_kwh": x.loc[mask, "consumption_kwh"], "expected_kwh": expected[mask],
            "deviation_ratio": deviation[mask], "score": score[mask],
        })
        pieces.append(part)
    out = pd.concat(pieces, ignore_index=True).sort_values(["customer_id", "jalali_year", "jalali_month", "rule"], kind="stable")
    return _rows(out, spec.TABLE_COLUMNS["analytics_anomalies"])


# ------------------------------------------------------------------ the engine
def run_pandas(bills: pd.DataFrame, customers: pd.DataFrame, regions: pd.DataFrame, as_of: date,
               params: AnomalyParams | None = None, top_n: int = spec.TOP_N) -> AnalyticsResult:
    params = params or AnomalyParams()
    started = time.perf_counter()
    d = _prepare(bills, customers, regions, as_of)

    monthly = _monthly(d)
    core = {
        "analytics_monthly": _rows(monthly, ("jalali_year", "jalali_month", "bills", "total_kwh", "avg_kwh_per_bill", "total_billed",
                                            "collected_amount", "unpaid_amount", "paid_on_time_bills", "paid_late_bills", "unpaid_bills", "settled_bills")),
        "analytics_category": _rows(_category(d, customers), spec.TABLE_COLUMNS["analytics_category"]),
        "analytics_province": _rows(_province(d, customers, regions), spec.TABLE_COLUMNS["analytics_province"]),
        "analytics_region": _rows(_region(d, customers), spec.TABLE_COLUMNS["analytics_region"]),
        "analytics_zone_monthly": _rows(_zone_monthly(d), spec.TABLE_COLUMNS["analytics_zone_monthly"]),
        "analytics_top_customers": _rows(_top_customers(d, top_n), spec.TABLE_COLUMNS["analytics_top_customers"]),
        "analytics_top_debtors": _rows(_top_debtors(d, top_n), spec.TABLE_COLUMNS["analytics_top_debtors"]),
        "analytics_anomalies": detect_anomalies(d, params),
        "histogram_raw": _histogram(d),
        "aging_raw": _aging(d),
    }
    status = d["payment_status"]
    base = {
        "bills": len(d), "total_kwh": d["consumption_kwh"].sum(), "total_billed": d["total_amount"].sum(),
        "total_payable": d["payable_amount"].sum(), "collected_amount": d["payable_paid"].sum(),
        "unpaid_amount": d["payable_unpaid"].sum(), "overdue_amount": d["payable_overdue"].sum(),
        "overdue_bills": d["is_overdue"].sum(), "paid_on_time_bills": d["is_on_time"].sum(), "paid_late_bills": d["is_late"].sum(),
        "residential_bills": d["is_residential"].sum(),
        "residential_over_pattern_bills": (d["over_pattern"] * d["is_residential"]).sum(),
        "residential_normalized_sum": d.loc[d["is_residential"], "normalized_kwh_30"].sum(),
    }
    labels = None
    if spec.LABEL_COLUMN in d.columns:
        labelled = d[d[spec.LABEL_COLUMN].notna()]
        labels = list(labelled[["customer_id", "jalali_year", "jalali_month", spec.LABEL_COLUMN]].itertuples(index=False, name=None))
    meta = {"bills_read": len(d), "customers_read": len(customers), "seconds": time.perf_counter() - started, "status_checked": int(status.notna().sum())}
    return spec.assemble_result("pandas", core, base, len(customers), labels, meta)
