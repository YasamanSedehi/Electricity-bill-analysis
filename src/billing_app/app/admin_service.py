"""What the admin dashboard reads: the Phase 4 result tables, the run history and the Phase 5 benchmark file.

The dashboard never aggregates bills itself. It only reads the small ``analytics_*`` tables (a few hundred rows) that
Spark wrote, so it opens instantly even when ``dbo.bills`` holds millions of rows, and a "refresh" is a separate job.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from billing_app.analytics import spec
from billing_app.app import formatting as fmt
from billing_app.benchmark import results as bench

RUN_COLUMNS = ("run_id", "engine", "started_at", "finished_at", "duration_seconds", "source", "bills_read", "customers_read", "spark_version", "notes")
ORDER_BY = {
    "analytics_kpis": "kpi_key",
    "analytics_monthly": "jalali_year, jalali_month",
    "analytics_yearly": "jalali_year",
    "analytics_category": "total_kwh DESC",
    "analytics_province": "province_fa",
    "analytics_region": "region_id",
    "analytics_zone_monthly": "climate_zone, jalali_year, jalali_month",
    "analytics_top_customers": "rank_no",
    "analytics_distribution": "bucket_start",
    "analytics_unpaid_aging": "bucket_order",
    "analytics_top_debtors": "rank_no",
    "analytics_anomalies": "score DESC, customer_id, jalali_year, jalali_month",
    "analytics_anomaly_eval": "kind, name",
}
ANOMALY_ROW_LIMIT = 5000  # the table can be long; the dashboard shows the highest scores
assert set(ORDER_BY) == set(spec.TABLE_COLUMNS), "ORDER_BY must name every analytics table"


@dataclass(frozen=True)
class RunInfo:
    run_id: int
    engine: str
    started_at: datetime | None
    finished_at: datetime | None
    duration_seconds: float | None
    source: str | None
    bills_read: int | None
    customers_read: int | None
    spark_version: str | None
    notes: str | None


@dataclass
class AdminData:
    run: RunInfo | None = None
    history: list[RunInfo] = field(default_factory=list)
    tables: dict[str, list[dict]] = field(default_factory=dict)
    category_names: dict[str, str] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)  # tables that could not be read

    @property
    def has_results(self) -> bool:
        return self.run is not None and bool(self.tables.get("analytics_kpis"))

    @property
    def kpis(self) -> dict[str, tuple[float, str]]:
        return {r["kpi_key"]: (r["kpi_value"], r["unit"]) for r in self.tables.get("analytics_kpis", [])}

    def rows(self, table: str) -> list[dict]:
        return self.tables.get(table, [])


def _plain(value):
    return float(value) if isinstance(value, Decimal) else value


def _to_datetime(value):
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def _to_date(value):
    from billing_app.app.customer_service import as_date

    return as_date(value)


class AdminRepository:
    def __init__(self, conn) -> None:
        self.conn = conn

    def read_table(self, table: str, limit: int | None = None) -> list[dict]:
        columns = spec.TABLE_COLUMNS[table]
        cursor = self.conn.cursor().execute(f"SELECT {', '.join(f'[{c}]' for c in columns)} FROM dbo.[{table}] ORDER BY {ORDER_BY[table]}")
        raw = cursor.fetchmany(limit) if limit else cursor.fetchall()
        rows = [dict(zip(columns, (_plain(v) for v in tuple(r)))) for r in raw]
        if "oldest_due_date" in columns:
            for row in rows:
                row["oldest_due_date"] = _to_date(row["oldest_due_date"])
        return rows

    def runs(self, limit: int = 10) -> list[RunInfo]:
        cursor = self.conn.cursor().execute(f"SELECT {', '.join(RUN_COLUMNS)} FROM dbo.analytics_runs ORDER BY run_id DESC")
        out = []
        for raw in cursor.fetchmany(limit):
            v = dict(zip(RUN_COLUMNS, tuple(raw)))
            out.append(RunInfo(int(v["run_id"]), v["engine"], _to_datetime(v["started_at"]), _to_datetime(v["finished_at"]),
                               None if v["duration_seconds"] is None else float(_plain(v["duration_seconds"])), v["source"],
                               None if v["bills_read"] is None else int(v["bills_read"]),
                               None if v["customers_read"] is None else int(v["customers_read"]), v["spark_version"], v["notes"]))
        return out

    def category_names(self) -> dict[str, str]:
        try:
            return {code: name for code, name in (tuple(r) for r in self.conn.cursor().execute("SELECT category_code, name_fa FROM dbo.tariff_categories").fetchall())}
        except Exception:  # noqa: BLE001
            return {}

    def load_all(self) -> AdminData:
        """Read everything the dashboard shows. A table that cannot be read is listed in ``missing``, not raised."""
        data = AdminData(category_names=self.category_names())
        try:
            data.history = self.runs()
            data.run = data.history[0] if data.history else None
        except Exception:  # noqa: BLE001
            data.missing.append("analytics_runs")
        for table in spec.TABLE_COLUMNS:
            try:
                data.tables[table] = self.read_table(table, ANOMALY_ROW_LIMIT if table == "analytics_anomalies" else None)
            except Exception:  # noqa: BLE001 - the 04_analytics.sql script was never run, or the table is gone
                data.tables[table] = []
                data.missing.append(table)
        return data


# ------------------------------------------------------------------------------------------------ presentation helpers
def kpi_cards(data: AdminData) -> list[tuple[str, str, str]]:
    """(key, Persian label, formatted value) in the order of ``formatting.KPI_FA``; KPIs not in the table are skipped."""
    cards = []
    kpis = data.kpis
    for key, (label, _kind) in fmt.KPI_FA.items():
        if key in kpis:
            value, unit = kpis[key]
            cards.append((key, label, fmt.kpi_text(key, value, unit)))
    return cards


def run_summary(run: RunInfo | None) -> str:
    if run is None:
        return "هنوز هیچ تحلیلی اجرا نشده است."
    engine = "Spark" if run.engine == "spark" else "pandas"
    parts = [f"آخرین اجرا: {fmt.datetime_text(run.finished_at)}", f"موتور: {engine}", f"مدت: {fmt.seconds(run.duration_seconds)}"]
    if run.bills_read:
        parts.append(f"{fmt.number(run.bills_read)} قبض")
    return "  |  ".join(parts)


def anomalies_by_rule(rows: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in rows:
        out[row["rule"]] = out.get(row["rule"], 0) + 1
    return out


# ------------------------------------------------------------------------------------------------ benchmark file
def load_benchmark(path: Path) -> dict | None:
    """The Phase 5 result file, or None when the benchmark has not been run (or the file is damaged)."""
    try:
        return bench.load_results(path)
    except (OSError, ValueError):
        return None


def benchmark_rows(results: dict) -> list[dict]:
    """One row per (task, dataset size) for the dashboard table; values are already formatted for display."""
    ms = bench.measurements_of(results)
    rows = []
    for task in bench.TASKS:
        for bills in sorted({m.bills for m in ms if m.task == task}):
            p = next((m for m in ms if m.engine == "pandas" and m.task == task and m.bills == bills), None)
            s = next((m for m in ms if m.engine == "spark" and m.task == task and m.bills == bills), None)
            ratio = bench.speedup(p, s)
            checks = [m.verified for m in (p, s) if m is not None and m.verified is not None]
            rows.append({
                "task": bench.TASK_LABELS_FA[task], "bills": bills,
                "pandas": _bench_cell(p), "spark": _bench_cell(s),
                "ratio": "—" if ratio is None else f"{fmt.number(ratio, 2)}×",
                "same": "—" if not checks else ("بله" if all(checks) else "خیر"),
                "ram_pandas": "—" if p is None or not p.peak_rss_mb else f"{fmt.number(p.peak_rss_mb / 1024, 2)} گیگابایت",
                "ram_spark": "—" if s is None or not s.peak_rss_mb else f"{fmt.number(s.peak_rss_mb / 1024, 2)} گیگابایت",
            })
    return rows


def _bench_cell(m) -> str:
    if m is None:
        return "—"
    if not m.ok:
        return {"memory_error": "کمبود حافظه", "timeout": "زمان تمام شد", "crashed": "از کار افتاد", "skipped": "—"}.get(m.status, "خطا")
    return fmt.seconds(m.warm)
