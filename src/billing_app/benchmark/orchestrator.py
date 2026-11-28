"""Runs the benchmark: makes the datasets, starts one worker process per session, checks answers, collects measurements.

Policy (explained in docs/phase5_design.md):

* **pandas: one fresh process per task.** pandas rarely gives memory back to the operating system, so a shared process
  would blame every task for the peak of the one before it. A fresh process also makes "import pandas" cost visible.
* **Spark: one process per dataset, all tasks in it.** Starting the JVM is a fixed cost that is reported separately
  (``startup_seconds``); inside the session the tasks run warm, as they would inside a long-running service.
* A task that fails (out of memory, crash, time-out) is a *result*: it is recorded, the chart shows it, and the benchmark
  carries on with the next size.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable

from billing_app.app.process import kill_process_tree
from billing_app.benchmark import results as R
from billing_app.benchmark.results import Measurement

PROJECT_ROOT = Path(__file__).resolve().parents[3]
WORKER = PROJECT_ROOT / "scripts" / "_benchmark_worker.py"
STATUS_SKIPPED = "skipped"


@dataclass(frozen=True)
class Dataset:
    customers: int
    bills: int
    path: Path
    as_of: date


def sessions_for(engine: str, tasks: list[str]) -> list[list[str]]:
    """Which tasks share a worker process (see the module docstring)."""
    return [[t] for t in tasks] if engine == "pandas" else [list(tasks)]


def dataset_dir(base_dir: Path, customers: int, months: int) -> Path:
    return Path(base_dir) / f"parquet_{customers}x{months}"


def ensure_dataset(customers: int, months: int, seed: int | None, base_dir: Path, regenerate: bool = False,
                   say: Callable[[str], None] = print) -> Dataset:
    """Return the Parquet dataset for this size, generating it first when it is missing or was made with other settings."""
    from billing_app.datagen import export

    target = dataset_dir(base_dir, customers, months)
    if not regenerate and (target / "bills").exists() and (target / export.MANIFEST_NAME).exists():
        manifest = export.read_manifest(target)
        if (manifest.get("customers_requested") == customers and manifest.get("months") == months
                and (seed is None or manifest.get("seed") == seed)):
            bills = int(manifest.get("checksums", {}).get("bills", customers * months))
            say(f"dataset {target.name}: reusing ({bills:,} bills)")
            return Dataset(customers, bills, target, date.fromisoformat(manifest["as_of"]))

    from billing_app.datagen.generator import generate_dataset
    from billing_app.datagen.params import load_params, with_overrides
    from billing_app.domain.regions import load_regions
    from billing_app.domain.tariff import load_tariff

    params = with_overrides(load_params(), customers=customers, months=months, seed=seed, use_faker=False)
    say(f"dataset {target.name}: generating {customers:,} customers x {months} months ...")
    dataset = generate_dataset(params, load_regions(), load_tariff())
    export.write_parquet(dataset, target)
    export.write_manifest(target, export.build_manifest(dataset, target))
    say(f"dataset {target.name}: {dataset.bill_count:,} bills written")
    return Dataset(customers, dataset.bill_count, target, params.as_of)


# ------------------------------------------------------------------------------------------------ worker process
def run_worker(engine: str, dataset: Dataset, tasks: list[str], repeats: int, timeout: float,
               python: str | None = None, worker: Path = WORKER) -> tuple[dict | None, str, str]:
    """Run one session. Returns (payload or None, status, message); status is 'ok', 'timeout' or 'crashed'."""
    python = python or sys.executable
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "session.json"
        cmd = [python, str(worker), "--engine", engine, "--parquet-dir", str(dataset.path), "--tasks", ",".join(tasks),
               "--repeats", str(repeats), "--as-of", dataset.as_of.isoformat(), "--out", str(out)]
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        proc = subprocess.Popen(cmd, cwd=PROJECT_ROOT, env=env, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
        try:
            _, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_process_tree(proc)
            proc.communicate()
            return _read_partial(out), "timeout", f"no answer within {timeout:.0f} s"
        payload = _read_partial(out)
        if payload is None:
            tail = " | ".join(line.strip() for line in (stderr or "").splitlines()[-4:] if line.strip())
            return None, "crashed", f"process ended with code {proc.returncode} and wrote no result. {tail}"[:400]
        return payload, "ok", ""


def _read_partial(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------------------------------------ payload -> measurements
def measurements_from_session(payload: dict | None, worker_status: str, message: str, engine: str,
                              dataset: Dataset, tasks: list[str]) -> tuple[list[Measurement], dict[str, list]]:
    """Turn what a worker wrote (or failed to write) into one Measurement per requested task, plus the answers."""
    out: list[Measurement] = []
    answers: dict[str, list] = {}
    fatal = (payload or {}).get("fatal")
    runs = (payload or {}).get("runs", {})
    for task in tasks:
        base = dict(engine=engine, customers=dataset.customers, bills=dataset.bills, task=task,
                    startup_seconds=(payload or {}).get("startup_seconds"))
        run = runs.get(task)
        if fatal:
            out.append(Measurement(**base, status="error", error=fatal))
        elif run is not None:
            out.append(Measurement(**base, status=run["status"], times=[float(t) for t in run["times"]],
                                   peak_rss_mb=run.get("peak_rss_mb"), error=run.get("error", "")))
            if run["status"] == R.STATUS_OK and run.get("result") is not None:
                answers[task] = [tuple(row) for row in run["result"]]
        elif worker_status != "ok":
            out.append(Measurement(**base, status=worker_status, error=message))
        else:
            out.append(Measurement(**base, status=STATUS_SKIPPED, error="not run: an earlier task in this session failed"))
    return out, answers


def verify_answers(measurements: list[Measurement], answers: dict[tuple[str, int, str], list]) -> None:
    """Mark every (size, task) where both engines finished with whether their answers agree (in place)."""
    for m in measurements:
        other = "spark" if m.engine == "pandas" else "pandas"
        mine, theirs = answers.get((m.engine, m.bills, m.task)), answers.get((other, m.bills, m.task))
        if mine is not None and theirs is not None:
            m.verified = R.rows_match(mine, theirs)
