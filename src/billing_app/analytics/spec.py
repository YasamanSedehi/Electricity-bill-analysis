"""Definitions shared by the Spark and pandas analytics engines.

Both engines must produce the *same* tables, so everything that is not a heavy aggregation lives here: the column
layout of every result table, the detector's thresholds, the aging buckets and histogram, the KPI formulas, the
evaluation of the anomaly detector against the injected truth, and the clean-up of values into plain Python types.

A result table is a list of tuples (small: at most a few thousand rows; the heavy lifting happens before the collect).
Floating-point values are *not* rounded here; SQL Server rounds when it stores them in DECIMAL columns.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime

TOP_N = 100
PAID_STATUSES = ("PAID_ON_TIME", "PAID_LATE")

# ---- consumption histogram (residential, 30-day kWh): [0,50), [50,100) ... [1000, infinity)
HISTOGRAM_WIDTH = 50
HISTOGRAM_LAST_START = 1000

# ---- aging of unpaid bills, in days past the due date as of the snapshot date
AGING_BUCKETS = (
    (0, "Not yet due"),   # days past due <= 0
    (1, "1-30 days"),
    (2, "31-60 days"),
    (3, "61-90 days"),
    (4, "Over 90 days"),
)


def aging_bucket(days_past_due: int) -> int:
    """Bucket order (0-4) for a number of days past the due date."""
    if days_past_due <= 0:
        return 0
    if days_past_due <= 30:
        return 1
    if days_past_due <= 60:
        return 2
    if days_past_due <= 90:
        return 3
    return 4


@dataclass(frozen=True)
class AnomalyParams:
    """Thresholds of the anomaly detector. z-scores are robust (median / MAD based), so they do not depend on outliers."""

    z_spike: float = 4.0  # a bill this many robust sigmas above the customer's own level is a spike candidate ...
    z_neighbour: float = 2.5  # ... if the previous and the next bill are both below this (isolated)
    z_shift: float = 4.0  # level shift between a customer's first and last months, in robust sigmas
    min_kwh: float = 30.0  # ignore tiny consumptions (30-day kWh)
    zero_min_typical_kwh: float = 5.0  # a zero bill is only unusual if the customer normally consumes more than this
    shift_window: int = 3  # months compared at the start and at the end of the series
    mad_scale: float = 1.4826  # converts the median absolute deviation into a standard-deviation equivalent


ANOMALY_RULES = (("ZERO", "bills"), ("SPIKE", "bills"), ("LEVEL_UP", "customers"), ("LEVEL_DOWN", "customers"))
INJECTED_TYPES = (("SPIKE", "bills"), ("ZERO", "bills"), ("SUSTAINED_HIGH", "customers"), ("SUSTAINED_DROP", "customers"))

# ---- result tables: name -> columns in order. Must match sql/04_analytics.sql (checked by a unit test).
TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "analytics_kpis": ("kpi_key", "kpi_value", "unit"),
    "analytics_monthly": (
        "jalali_year", "jalali_month", "bills", "total_kwh", "avg_kwh_per_bill", "total_billed", "collected_amount",
        "unpaid_amount", "paid_on_time_bills", "paid_late_bills", "unpaid_bills", "settled_bills", "kwh_change_pct",
    ),
    "analytics_yearly": ("jalali_year", "months_covered", "bills", "total_kwh", "avg_kwh_per_bill", "avg_kwh_per_month", "total_billed"),
    "analytics_category": ("category_code", "customers", "bills", "total_kwh", "avg_kwh_per_bill", "total_billed", "unpaid_amount", "unpaid_rate_pct"),
    "analytics_province": (
        "province_fa", "climate_zone", "customers", "bills", "total_kwh", "avg_kwh_per_bill", "residential_avg_kwh_30d",
        "pct_over_pattern", "total_billed", "unpaid_amount", "overdue_amount",
    ),
    "analytics_region": (
        "region_id", "province_fa", "area_fa", "climate_zone", "customers", "bills", "total_kwh", "avg_kwh_per_bill",
        "stddev_kwh_per_bill", "median_kwh_per_bill", "max_kwh_per_bill", "total_billed", "unpaid_amount",
    ),
    "analytics_zone_monthly": ("climate_zone", "jalali_year", "jalali_month", "bills", "avg_kwh_30d"),
    "analytics_top_customers": ("rank_no", "customer_id", "category_code", "region_id", "total_kwh", "avg_monthly_kwh", "total_billed"),
    "analytics_distribution": ("bucket_start", "bucket_end", "bills"),
    "analytics_unpaid_aging": ("bucket_order", "bucket", "bills", "amount"),
    "analytics_top_debtors": ("rank_no", "customer_id", "category_code", "overdue_bills", "overdue_amount", "oldest_due_date"),
    "analytics_anomalies": ("customer_id", "jalali_year", "jalali_month", "rule", "consumption_kwh", "expected_kwh", "deviation_ratio", "score"),
    "analytics_anomaly_eval": ("kind", "name", "unit", "total", "matched", "pct"),
}
TABLE_NAMES = tuple(TABLE_COLUMNS)

# ---- columns an engine needs in its three inputs
BILL_INPUT_COLUMNS = (
    "customer_id", "jalali_year", "jalali_month", "consumption_kwh", "normalized_kwh_30", "total_amount",
    "payable_amount", "payment_status", "due_date",
)
LABEL_COLUMN = "anomaly_type"  # optional ground truth (Parquet only)
CUSTOMER_INPUT_COLUMNS = ("customer_id", "category_code", "region_id")
REGION_INPUT_COLUMNS = ("region_id", "province_fa", "area_fa", "climate_zone", "consumption_pattern_kwh")


@dataclass
class AnalyticsResult:
    engine: str
    tables: dict[str, list[tuple]]
    kpis: dict[str, tuple[float, str]]
    meta: dict = field(default_factory=dict)  # bills_read, customers_read, seconds, ...

    def kpi(self, key: str) -> float:
        return self.kpis[key][0]


# ------------------------------------------------------------------ value clean-up
def clean_value(value):
    """Plain Python value: numpy scalars -> int/float, NaN / NaT -> None, timestamps -> date."""
    if value is None or type(value).__name__ == "NaTType":  # check NaT first: it is also a datetime subclass
        return None
    if hasattr(value, "item") and not isinstance(value, (str, bytes, date)):
        try:
            value = value.item()
        except (ValueError, AttributeError):
            pass
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, datetime):
        return value.date()
    return value


def clean_rows(rows) -> list[tuple]:
    return [tuple(clean_value(v) for v in row) for row in rows]


# ------------------------------------------------------------------ derived tables
def add_month_over_month(rows: list[tuple]) -> list[tuple]:
    """Append kwh_change_pct (vs the previous month) to monthly rows (year, month, bills, total_kwh, ...)."""
    out, previous = [], None
    for row in sorted(rows, key=lambda r: (r[0], r[1])):
        total_kwh = row[3]
        change = None if not previous else 100.0 * (total_kwh - previous) / previous
        out.append((*row, change))
        previous = total_kwh
    return out


def yearly_from_monthly(monthly_rows: list[tuple]) -> list[tuple]:
    """Yearly table from the 12-column monthly rows: (year, months_covered, bills, total_kwh, avg per bill, avg per month, billed)."""
    years: dict[int, list] = {}
    for row in monthly_rows:
        entry = years.setdefault(row[0], [0, 0, 0, 0])  # months, bills, kWh, billed
        entry[0] += 1
        entry[1] += row[2]
        entry[2] += row[3]
        entry[3] += row[5]
    return [
        (year, months, bills, kwh, kwh / bills if bills else None, kwh / months, billed)
        for year, (months, bills, kwh, billed) in sorted(years.items())
    ]


def fill_histogram(counts: dict[int, int]) -> list[tuple]:
    """Every bucket from 0 to the last (open-ended) one, zero-filled so charts have no gaps."""
    rows = []
    for start in range(0, HISTOGRAM_LAST_START + 1, HISTOGRAM_WIDTH):
        end = None if start == HISTOGRAM_LAST_START else start + HISTOGRAM_WIDTH
        rows.append((start, end, int(counts.get(start, 0))))
    return rows


def fill_aging(stats: dict[int, tuple[int, int]]) -> list[tuple]:
    """All five aging buckets, zero-filled. ``stats`` maps bucket order -> (bills, amount)."""
    return [(order, name, *(stats.get(order, (0, 0)))) for order, name in AGING_BUCKETS]


def histogram_start(normalized_kwh: float) -> int:
    return min(int(normalized_kwh // HISTOGRAM_WIDTH) * HISTOGRAM_WIDTH, HISTOGRAM_LAST_START)


def percentage(part: float, whole: float) -> float | None:
    return None if not whole else 100.0 * part / whole


# ------------------------------------------------------------------ anomaly evaluation
def evaluate_anomalies(anomalies: list[tuple], labels: list[tuple] | None) -> list[tuple]:
    """Score the detector against the injected truth.

    ``anomalies``: rows of analytics_anomalies. ``labels``: (customer_id, year, month, anomaly_type) of every labelled bill,
    or None when the data has no ground truth (then there is nothing to evaluate).

    RULE rows: of the units a rule flagged, how many really contain an injected anomaly (precision).
               Bill rules (ZERO, SPIKE) flag bills; level rules flag customers.
    INJECTED rows: of the injected units of each type, how many did the detector flag with any rule (recall).
               SPIKE / ZERO are bills; SUSTAINED_* are customers (the unit worth sending an inspector to).
    """
    if labels is None:
        return []
    labelled_bills = {(c, y, m): t for c, y, m, t in labels}
    labelled_customers = {c for c, _, _, _ in labels}
    flagged_bills = {(r[0], r[1], r[2]) for r in anomalies}
    flagged_customers = {r[0] for r in anomalies}

    rows = []
    for rule, unit in ANOMALY_RULES:
        if unit == "bills":
            units = {(r[0], r[1], r[2]) for r in anomalies if r[3] == rule}
            matched = len(units & labelled_bills.keys())
        else:
            units = {r[0] for r in anomalies if r[3] == rule}
            matched = len(units & labelled_customers)
        rows.append(("RULE", rule, unit, len(units), matched, percentage(matched, len(units))))
    for injected_type, unit in INJECTED_TYPES:
        if unit == "bills":
            units = {key for key, t in labelled_bills.items() if t == injected_type}
            matched = len(units & flagged_bills)
        else:
            units = {key[0] for key, t in labelled_bills.items() if t == injected_type}
            matched = len(units & flagged_customers)
        rows.append(("INJECTED", injected_type, unit, len(units), matched, percentage(matched, len(units))))
    return rows


# ------------------------------------------------------------------ KPIs
BASE_KEYS = (
    "bills", "total_kwh", "total_billed", "total_payable", "collected_amount", "unpaid_amount", "overdue_amount",
    "overdue_bills", "paid_on_time_bills", "paid_late_bills", "residential_bills", "residential_over_pattern_bills",
    "residential_normalized_sum",
)


def build_kpis(base: dict, customers: int, anomalies: list[tuple]) -> dict[str, tuple[float, str]]:
    """Headline numbers of the admin dashboard from one row of base aggregates."""
    bills = base["bills"]
    collected, unpaid = base["collected_amount"], base["unpaid_amount"]
    on_time, late = base["paid_on_time_bills"], base["paid_late_bills"]
    resi = base["residential_bills"]
    return {
        "total_customers": (customers, "count"),
        "total_bills": (bills, "count"),
        "total_consumption_kwh": (base["total_kwh"], "kWh"),
        "avg_consumption_kwh_per_bill": (base["total_kwh"] / bills if bills else 0.0, "kWh"),
        "avg_residential_kwh_30d": (base["residential_normalized_sum"] / resi if resi else 0.0, "kWh"),
        "total_revenue_billed": (base["total_billed"], "rial"),
        "total_payable": (base["total_payable"], "rial"),
        "amount_collected": (collected, "rial"),
        "amount_unpaid": (unpaid, "rial"),
        "amount_overdue": (base["overdue_amount"], "rial"),
        "overdue_bills": (base["overdue_bills"], "count"),
        "collection_rate_pct": (100.0 * collected / (collected + unpaid) if collected + unpaid else 0.0, "percent"),
        "late_payment_rate_pct": (100.0 * late / (on_time + late) if on_time + late else 0.0, "percent"),
        "residential_over_pattern_pct": (100.0 * base["residential_over_pattern_bills"] / resi if resi else 0.0, "percent"),
        "anomaly_bills_flagged": (len({(r[0], r[1], r[2]) for r in anomalies}), "count"),
        "anomaly_customers_flagged": (len({r[0] for r in anomalies}), "count"),
    }


def assemble_result(engine: str, core: dict[str, list[tuple]], base: dict, customers_total: int,
                    labels: list[tuple] | None, meta: dict) -> AnalyticsResult:
    """Complete the per-engine tables (month-over-month, zero-filled histogram / aging, evaluation, KPIs)."""
    tables = {name: clean_rows(rows) for name, rows in core.items()}
    tables["analytics_yearly"] = clean_rows(yearly_from_monthly(tables["analytics_monthly"]))
    tables["analytics_monthly"] = clean_rows(add_month_over_month(tables["analytics_monthly"]))
    tables["analytics_distribution"] = fill_histogram({row[0]: row[1] for row in tables.pop("histogram_raw")})
    tables["analytics_unpaid_aging"] = fill_aging({row[0]: (row[1], row[2]) for row in tables.pop("aging_raw")})
    anomalies = tables["analytics_anomalies"]
    tables["analytics_anomaly_eval"] = clean_rows(evaluate_anomalies(anomalies, None if labels is None else clean_rows(labels)))
    kpis = build_kpis({k: clean_value(base[k]) or 0 for k in BASE_KEYS}, customers_total, anomalies)
    tables["analytics_kpis"] = sorted((key, float(value), unit) for key, (value, unit) in kpis.items())
    for name, columns in TABLE_COLUMNS.items():
        for row in tables[name][:1]:
            if len(row) != len(columns):
                raise ValueError(f"{name}: rows have {len(row)} columns, the layout has {len(columns)}")
    return AnalyticsResult(engine=engine, tables={name: tables[name] for name in TABLE_COLUMNS}, kpis=kpis, meta=meta)
