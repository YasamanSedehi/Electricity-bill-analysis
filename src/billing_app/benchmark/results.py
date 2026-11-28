"""Benchmark results: the data model, the statistics and the JSON / CSV files.

One *measurement* is one (engine, dataset size, task) combination. A measurement keeps every repetition, because the
first run of a task is special (cold operating-system file cache, cold JIT, Spark's first shuffle) and the report must
be able to show both the first run and the warm runs.

Nothing here needs pandas, Spark or a database, so all of it is unit-tested.
"""
from __future__ import annotations

import csv
import json
import math
import platform
import statistics
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

ENGINES = ("pandas", "spark")
TASKS = ("scan", "monthly", "province", "top_customers", "full_analytics")
TASK_LABELS_FA = {
    "scan": "خواندن و جمع کل",
    "monthly": "مصرف ماهانه",
    "province": "آمار استان (join)",
    "top_customers": "پرمصرف‌ترین مشتریان",
    "full_analytics": "تحلیل کامل فاز ۴",
}
TASK_LABELS_EN = {
    "scan": "Read + total",
    "monthly": "Monthly totals",
    "province": "Province stats (join)",
    "top_customers": "Top customers",
    "full_analytics": "Full Phase 4 analytics",
}
STATUS_OK = "ok"
FAILURE_STATUSES = ("memory_error", "error", "crashed", "timeout")


@dataclass
class Measurement:
    engine: str
    customers: int
    bills: int
    task: str
    status: str = STATUS_OK
    times: list[float] = field(default_factory=list)  # seconds, in run order
    peak_rss_mb: float | None = None  # peak memory of the process tree while the task ran
    startup_seconds: float | None = None  # importing pandas / starting the Spark session (not in ``times``)
    verified: bool | None = None  # True when both engines gave the same answer; None when it could not be compared
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.status == STATUS_OK and bool(self.times)

    @property
    def first(self) -> float | None:
        return self.times[0] if self.times else None

    @property
    def warm(self) -> float | None:
        """Median of the repeats after the first (the first one alone when there is only one)."""
        if not self.times:
            return None
        return statistics.median(self.times[1:] if len(self.times) > 1 else self.times)

    @property
    def best(self) -> float | None:
        return min(self.times) if self.times else None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "Measurement":
        known = {name for name in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in raw.items() if k in known})


# ---------------------------------------------------------------------------------------------- environment
def collect_environment(settings=None) -> dict:
    """Facts about the machine and the library versions: a benchmark number without them means little."""
    info: dict = {
        "collected_at": datetime.now().isoformat(timespec="seconds"),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "processor": platform.processor() or platform.machine(),
    }
    try:
        import os

        import psutil

        info["cpu_cores_logical"] = os.cpu_count()
        info["cpu_cores_physical"] = psutil.cpu_count(logical=False)
        info["ram_gb"] = round(psutil.virtual_memory().total / 1024**3, 1)
    except ImportError:
        pass
    for module in ("pandas", "numpy", "pyarrow", "pyspark"):
        try:
            info[module] = __import__(module).__version__
        except ImportError:
            info[module] = None
    if settings is not None:
        info["spark_master"] = settings.get("spark.master")
        info["spark_driver_memory"] = settings.get("spark.driver_memory")
        info["spark_shuffle_partitions"] = settings.get("spark.shuffle_partitions")
    return info


# ---------------------------------------------------------------------------------------------- the result file
def new_results(environment: dict, repeats: int, months: int) -> dict:
    return {"version": 1, "environment": environment, "repeats": repeats, "months": months, "measurements": []}


def save_results(path: Path, results: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")


def load_results(path: Path) -> dict:
    results = json.loads(Path(path).read_text(encoding="utf-8"))
    if "measurements" not in results:
        raise ValueError(f"{path} is not a benchmark result file")
    return results


def measurements_of(results: dict) -> list[Measurement]:
    return [Measurement.from_dict(m) for m in results.get("measurements", [])]


def write_csv(path: Path, measurements: list[Measurement]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    columns = ("engine", "customers", "bills", "task", "status", "first_s", "warm_median_s", "best_s", "peak_rss_mb",
               "startup_s", "verified", "runs", "error")
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        for m in measurements:
            writer.writerow([
                m.engine, m.customers, m.bills, m.task, m.status, _r(m.first), _r(m.warm), _r(m.best),
                _r(m.peak_rss_mb, 0), _r(m.startup_seconds), m.verified, len(m.times), m.error[:200],
            ])


def _r(value, digits: int = 3):
    return "" if value is None else round(value, digits)


# ---------------------------------------------------------------------------------------------- comparing answers
def rows_match(left, right, rel_tol: float = 1e-6, abs_tol: float = 1e-9) -> bool:
    """True when two small result tables (lists of tuples) hold the same values (floats to a relative tolerance)."""
    if left is None or right is None or len(left) != len(right):
        return False
    for a_row, b_row in zip(left, right):
        if len(a_row) != len(b_row):
            return False
        for a, b in zip(a_row, b_row):
            if a is None or b is None:
                if not (a is None and b is None):
                    return False
            elif isinstance(a, float) or isinstance(b, float):
                if not math.isclose(float(a), float(b), rel_tol=rel_tol, abs_tol=abs_tol):
                    return False
            elif a != b:
                return False
    return True


# ---------------------------------------------------------------------------------------------- statistics
def lookup(measurements: list[Measurement], engine: str, task: str) -> list[Measurement]:
    """The measurements of one engine and task, smallest dataset first."""
    return sorted((m for m in measurements if m.engine == engine and m.task == task), key=lambda m: m.bills)


def speedup(pandas_m: Measurement | None, spark_m: Measurement | None) -> float | None:
    """pandas time / Spark time (warm). Above 1 means Spark is faster; None when either run failed."""
    if pandas_m is None or spark_m is None or not (pandas_m.ok and spark_m.ok):
        return None
    return pandas_m.warm / spark_m.warm if spark_m.warm else None


def crossover_bills(points: list[tuple[int, float, float]]) -> float | None:
    """Dataset size (bills) at which Spark becomes faster than pandas, or None.

    ``points`` are (bills, pandas seconds, Spark seconds), both measured. The crossing is found between the first two
    neighbouring sizes where the winner changes (pandas faster -> Spark faster), by straight-line interpolation of
    log(pandas / Spark) against log(bills). If Spark is already faster at the smallest size, or never catches up, the
    answer is None: the benchmark only reports what it measured and never extrapolates.
    """
    pts = sorted(p for p in points if p[1] > 0 and p[2] > 0)
    for (b0, p0, s0), (b1, p1, s1) in zip(pts, pts[1:]):
        r0, r1 = math.log(p0 / s0), math.log(p1 / s1)
        if r0 < 0 <= r1:
            if r1 == r0:
                return float(b1)
            t = (0 - r0) / (r1 - r0)
            return math.exp(math.log(b0) + t * (math.log(b1) - math.log(b0)))
    return None


def fit_line(xs: list[float], ys: list[float]) -> tuple[float, float] | None:
    """Least-squares line y = a + b * x (None for fewer than two distinct x values)."""
    if len(xs) < 2 or len(set(xs)) < 2:
        return None
    mean_x, mean_y = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mean_x) ** 2 for x in xs)
    b = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / sxx
    return mean_y - b * mean_x, b


def projected_memory_mb(measurements: list[Measurement], engine: str, task: str, bills: int) -> float | None:
    """ESTIMATE of peak memory for ``bills`` rows from a straight line through the measured sizes (never a measurement)."""
    pts = [(m.bills, m.peak_rss_mb) for m in lookup(measurements, engine, task) if m.ok and m.peak_rss_mb]
    line = fit_line([float(p[0]) for p in pts], [float(p[1]) for p in pts])
    if line is None:
        return None
    a, b = line
    return max(0.0, a + b * bills)


def max_bills_in_ram(measurements: list[Measurement], engine: str, task: str, ram_mb: float, headroom: float = 0.8) -> float | None:
    """ESTIMATE of how many bills fit in ``headroom`` x RAM, from the same straight line."""
    pts = [(m.bills, m.peak_rss_mb) for m in lookup(measurements, engine, task) if m.ok and m.peak_rss_mb]
    line = fit_line([float(p[0]) for p in pts], [float(p[1]) for p in pts])
    if line is None or line[1] <= 0:
        return None
    a, b = line
    return max(0.0, (ram_mb * headroom - a) / b)


# ---------------------------------------------------------------------------------------------- text report
def format_seconds(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value * 1000:.0f} ms" if value < 1 else f"{value:.2f} s"


def summary_lines(results: dict) -> list[str]:
    """Plain ASCII table: one block per task, one row per dataset size."""
    ms = measurements_of(results)
    out: list[str] = []
    sizes = sorted({m.bills for m in ms})
    for task in TASKS:
        if not any(m.task == task for m in ms):
            continue
        out.append(f"\n{TASK_LABELS_EN[task]}   (warm median of the repeats; first run in brackets)")
        out.append(f"  {'bills':>10}  {'pandas':>20}  {'Spark':>20}  {'pandas/Spark':>13}  {'same answer':>11}  {'RAM pandas':>10}  {'RAM Spark':>10}")
        for bills in sizes:
            p = next((m for m in ms if m.engine == "pandas" and m.task == task and m.bills == bills), None)
            s = next((m for m in ms if m.engine == "spark" and m.task == task and m.bills == bills), None)
            if p is None and s is None:
                continue
            ratio = speedup(p, s)
            verified = [m.verified for m in (p, s) if m is not None and m.verified is not None]
            out.append(
                f"  {bills:>10,}  {_cell(p):>20}  {_cell(s):>20}  {('-' if ratio is None else f'{ratio:.2f}x'):>13}  "
                f"{('-' if not verified else ('yes' if all(verified) else 'NO')):>11}  {_mem(p):>10}  {_mem(s):>10}"
            )
        points = [(p.bills, p.warm, s.warm) for p in lookup(ms, "pandas", task) for s in lookup(ms, "spark", task)
                  if p.bills == s.bills and p.ok and s.ok]
        if len(points) >= 2:
            cross = crossover_bills(points)
            fastest = "Spark" if points[-1][1] > points[-1][2] else "pandas"
            out.append("  crossover: " + (f"Spark becomes faster at about {cross:,.0f} bills" if cross else
                                          f"none inside the measured range ({fastest} is faster at the largest size)"))
    return out


def _cell(m: Measurement | None) -> str:
    if m is None:
        return "-"
    if not m.ok:
        return {"memory_error": "OUT OF MEMORY", "timeout": "TIMEOUT", "crashed": "CRASHED", "skipped": "-"}.get(m.status, "ERROR")
    base = format_seconds(m.warm)
    return base if len(m.times) < 2 else f"{base} ({format_seconds(m.first)})"


def _mem(m: Measurement | None) -> str:
    return "-" if m is None or m.peak_rss_mb is None else f"{m.peak_rss_mb / 1024:.2f} GB"
