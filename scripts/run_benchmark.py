"""Phase 5: pandas vs Spark benchmark.

    python scripts/run_benchmark.py --quick                  # about 2 minutes: 24,000 and 120,000 bills
    python scripts/run_benchmark.py                          # default: 60,000 / 240,000 / 600,000 / 1,200,000 bills
    python scripts/run_benchmark.py --large                  # adds a 5-million-bill dataset (needs ~8 GB free disk and a lot of RAM)
    python scripts/run_benchmark.py --engines spark          # one engine only (results are merged into the same file)
    python scripts/run_benchmark.py --sizes 10000,50000 --repeats 5 --tasks scan,monthly

What it measures (docs/phase5_design.md): five tasks, each from the Parquet files to a small result: read + total, monthly
totals, province statistics with a join, top customers, and the complete Phase 4 analytics. For every dataset size it
reports the first run, the warm median, the peak memory (Python + the Spark JVM), the engine start-up cost, and whether
pandas and Spark computed the SAME answer. Failures such as "pandas ran out of memory" are results and are recorded.

Output: data/benchmark/results.json (read by the admin dashboard), results.csv, benchmark.png.
"""
import _bootstrap  # noqa: F401

import argparse
import sys
import time
from pathlib import Path

from billing_app.benchmark import chart, orchestrator
from billing_app.benchmark import results as R
from billing_app.config import load_settings
from billing_app.utils.smoke import Report, Status

DEFAULT_SIZES = (5_000, 20_000, 50_000, 100_000)  # customers; x 12 months = 60k .. 1.2M bills
QUICK_SIZES = (2_000, 10_000)
LARGE_SIZE = 417_000  # about 5 million bills


def parse_list(text: str, allowed: tuple[str, ...] | None, what: str) -> list[str]:
    items = [t.strip() for t in text.split(",") if t.strip()]
    if allowed is not None:
        unknown = [t for t in items if t not in allowed]
        if unknown:
            raise SystemExit(f"unknown {what}: {', '.join(unknown)} (choose from {', '.join(allowed)})")
    return items


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sizes", help="customers per dataset, comma separated (12 bills each by default)")
    parser.add_argument("--quick", action="store_true", help="small datasets and 2 repeats (smoke test of the benchmark itself)")
    parser.add_argument("--large", action="store_true", help=f"also run {LARGE_SIZE:,} customers (about 5 million bills)")
    parser.add_argument("--months", type=int, default=12, help="bills per customer (default 12)")
    parser.add_argument("--repeats", type=int, help="runs per task (default 3, 2 with --quick); the first is reported separately")
    parser.add_argument("--engines", default="pandas,spark")
    parser.add_argument("--tasks", default=",".join(R.TASKS))
    parser.add_argument("--timeout", type=float, default=3600, help="seconds allowed for one worker session (default 3600)")
    parser.add_argument("--seed", type=int, help="generator seed (default: config/datagen.toml)")
    parser.add_argument("--regenerate", action="store_true", help="rebuild the benchmark datasets even if they exist")
    parser.add_argument("--fresh", action="store_true", help="start a new results file instead of merging into the old one")
    parser.add_argument("--data-dir", type=Path, help="default: <data_dir>/benchmark")
    args = parser.parse_args()

    report = Report("Phase 5 - pandas vs Spark benchmark")
    settings = load_settings()
    base = args.data_dir or settings.path("paths.data_dir") / "benchmark"
    engines = parse_list(args.engines, R.ENGINES, "engine")
    tasks = parse_list(args.tasks, R.TASKS, "task")
    repeats = args.repeats or (2 if args.quick else 3)
    sizes = [int(s) for s in parse_list(args.sizes, None, "size")] if args.sizes else list(QUICK_SIZES if args.quick else DEFAULT_SIZES)
    if args.large:
        sizes.append(LARGE_SIZE)
    sizes = sorted(set(sizes))

    missing = [m for m in ("pyarrow", "pandas", "psutil") if _missing(m)]
    if "spark" in engines and _missing("pyspark"):
        missing.append("pyspark")
    if missing:
        report.add("Libraries", Status.FAIL, f"missing: {', '.join(missing)}", "pip install -r requirements.txt")
        return report.finish()
    report.add("Plan", Status.INFO, f"engines {', '.join(engines)}; tasks {', '.join(tasks)}; sizes {', '.join(f'{s:,}' for s in sizes)} customers x {args.months} months; {repeats} runs each")

    results_path = base / "results.json"
    if results_path.exists() and not args.fresh:
        results = R.load_results(results_path)
        results["environment"] = R.collect_environment(settings)
        results["repeats"], results["months"] = repeats, args.months
    else:
        results = R.new_results(R.collect_environment(settings), repeats, args.months)

    answers: dict[tuple[str, int, str], list] = {}
    started = time.perf_counter()
    try:
        for customers in sizes:
            try:
                dataset = orchestrator.ensure_dataset(customers, args.months, args.seed, base, args.regenerate, say=lambda m: print(f"  {m}"))
            except MemoryError:
                report.add(f"Dataset {customers:,}", Status.FAIL, "not enough memory to generate this dataset", "Use smaller --sizes.")
                continue
            except Exception as exc:  # noqa: BLE001
                report.add(f"Dataset {customers:,}", Status.FAIL, f"{type(exc).__name__}: {str(exc)[:300]}")
                continue
            new: list[R.Measurement] = []
            for engine in engines:
                for session_tasks in orchestrator.sessions_for(engine, tasks):
                    print(f"\n  >> {engine}: {dataset.bills:,} bills, tasks {', '.join(session_tasks)}")
                    payload, worker_status, message = orchestrator.run_worker(engine, dataset, session_tasks, repeats, args.timeout)
                    measured, got = orchestrator.measurements_from_session(payload, worker_status, message, engine, dataset, session_tasks)
                    new.extend(measured)
                    answers.update({(engine, dataset.bills, t): rows for t, rows in got.items()})
            orchestrator.verify_answers(new, answers)
            # replace older measurements of the same (engine, size, task) with the new ones
            keys = {(m.engine, m.bills, m.task) for m in new}
            kept = [m for m in R.measurements_of(results) if (m.engine, m.bills, m.task) not in keys]
            results["measurements"] = [m.to_dict() for m in (*kept, *new)]
            R.save_results(results_path, results)  # after every size, so a crash later loses nothing
            wrong = [m for m in new if m.verified is False]
            failed = [m for m in new if m.status in R.FAILURE_STATUSES]
            detail = f"{dataset.bills:,} bills: " + ", ".join(f"{e} {sum(1 for m in new if m.engine == e and m.ok)}/{sum(1 for m in new if m.engine == e)} tasks ok" for e in engines)
            if wrong:
                report.add(f"Answers {dataset.bills:,}", Status.FAIL, "pandas and Spark DISAGREE on: " + ", ".join(sorted({m.task for m in wrong})),
                           "The comparison is meaningless until this is fixed. Run: python scripts/check_analytics.py")
            report.add(f"Measured {dataset.bills:,}", Status.WARN if failed else Status.PASS, detail + ("; failures: " + ", ".join(f"{m.engine}/{m.task}={m.status}" for m in failed) if failed else ""))
    except KeyboardInterrupt:
        report.add("Interrupted", Status.WARN, "partial results were saved")

    ms = R.measurements_of(results)
    if not ms:
        report.add("Results", Status.FAIL, "nothing was measured")
        return report.finish()
    R.write_csv(base / "results.csv", ms)
    try:
        from billing_app.gui.charts import setup_matplotlib

        setup_matplotlib(settings)
        chart.save_figure(results, base / "benchmark.png")
        report.add("Chart", Status.PASS, str(base / "benchmark.png"))
    except Exception as exc:  # noqa: BLE001
        report.add("Chart", Status.WARN, f"{type(exc).__name__}: {str(exc)[:200]}", "The numbers are still in results.json / results.csv.")

    print("\n".join(R.summary_lines(results)))
    env = results["environment"]
    print(f"\n  machine: {env.get('cpu_cores_logical')} logical cores, {env.get('ram_gb')} GB RAM; pandas {env.get('pandas')}, pyspark {env.get('pyspark')}")
    for engine in R.ENGINES:
        starts = [m.startup_seconds for m in ms if m.engine == engine and m.startup_seconds]
        if starts:
            print(f"  {engine} start-up (import / session): median {sorted(starts)[len(starts) // 2]:.2f} s  (not included in the task times above)")
    ram_mb = (env.get("ram_gb") or 0) * 1024
    if ram_mb:
        for engine in R.ENGINES:
            limit = R.max_bills_in_ram(ms, engine, "full_analytics", ram_mb)
            if limit:
                print(f"  ESTIMATE (straight line through the measured sizes): {engine} full analytics fits about {limit / 1e6:.1f} million bills in 80% of this RAM")
    print(f"  total benchmark time: {time.perf_counter() - started:.0f} s;  files: {base}")
    return report.finish()


def _missing(module: str) -> bool:
    try:
        __import__(module)
        return False
    except ImportError:
        return True


if __name__ == "__main__":
    sys.exit(main())
