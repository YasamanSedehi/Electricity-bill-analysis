"""One benchmark session in a fresh process: one engine, one dataset, a list of tasks. Started by run_benchmark.py.

    python scripts/_benchmark_worker.py --engine pandas --parquet-dir data/benchmark/parquet_20000 --tasks scan --out out.json

A new process per session means memory from earlier work cannot leak into a measurement, and the pandas import time and
the Spark start-up time are measured honestly. The answer of every task is written to the output file so that the
orchestrator can check that pandas and Spark computed the same thing.
"""
import _bootstrap  # noqa: F401

import argparse
import json
import sys
import time
from datetime import date
from pathlib import Path

from billing_app.benchmark import measure, tasks
from billing_app.benchmark.results import STATUS_OK


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--engine", choices=("pandas", "spark"), required=True)
    parser.add_argument("--parquet-dir", type=Path, required=True)
    parser.add_argument("--tasks", required=True, help="comma-separated task names")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--as-of", required=True, help="snapshot date, YYYY-MM-DD")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    as_of = date.fromisoformat(args.as_of)
    wanted = [t.strip() for t in args.tasks.split(",") if t.strip()]
    payload: dict = {"engine": args.engine, "startup_seconds": None, "runs": {}}

    spark = None
    started = time.perf_counter()
    try:
        if args.engine == "pandas":
            import pandas  # noqa: F401  (import time counts as the pandas "start-up")
            import pyarrow  # noqa: F401
        else:
            from billing_app.config import load_settings
            from billing_app.spark.session import get_spark

            spark = get_spark(load_settings(), app_name="electricity-benchmark")
        payload["startup_seconds"] = time.perf_counter() - started
    except Exception as exc:  # noqa: BLE001
        payload["fatal"] = f"{type(exc).__name__}: {str(exc)[:400]}"
        args.out.write_text(json.dumps(payload), encoding="utf-8")
        return 2

    try:
        with measure.MemorySampler() as sampler:
            for task in wanted:
                if args.engine == "pandas":
                    run = measure.run_task(lambda t=task: tasks.pandas_task(t, args.parquet_dir, as_of), args.repeats, sampler)
                else:
                    run = measure.run_task(lambda t=task: tasks.spark_task(spark, t, args.parquet_dir, as_of), args.repeats, sampler)
                payload["runs"][task] = {
                    "status": run.status, "times": run.times, "peak_rss_mb": run.peak_rss_mb,
                    "result": run.result if run.status == STATUS_OK else None, "error": run.error,
                }
                print(f"  [{args.engine}] {task}: {run.status}" + (f", {', '.join(f'{t:.2f}s' for t in run.times)}" if run.times else ""), flush=True)
                if run.status != STATUS_OK:
                    break  # the process is probably in a bad state after an out-of-memory failure
    finally:
        if spark is not None:
            from billing_app.spark.session import stop_spark

            stop_spark(spark)
        args.out.write_text(json.dumps(payload, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
