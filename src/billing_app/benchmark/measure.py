"""Timing and memory measurement for one benchmark task.

Memory: Spark in local mode runs in a *separate* JVM process started by Python, so the memory of the Python process
alone says nothing about Spark. ``MemorySampler`` therefore adds up the resident memory (RSS) of the Python process
and all of its children, sampled in a background thread, and keeps the peak.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import Callable

from billing_app.benchmark.results import FAILURE_STATUSES, STATUS_OK, Measurement  # noqa: F401


class MemorySampler:
    """Peak resident memory (MB) of this process and its children, sampled every ``interval`` seconds."""

    def __init__(self, interval: float = 0.05) -> None:
        import psutil

        self._psutil = psutil
        self._process = psutil.Process(os.getpid())
        self._interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._peak = 0.0

    def current_mb(self) -> float:
        total = 0
        try:
            processes = [self._process, *self._process.children(recursive=True)]
        except self._psutil.Error:
            processes = [self._process]
        for process in processes:
            try:
                total += process.memory_info().rss
            except self._psutil.Error:  # a child ended between listing and reading
                continue
        return total / 1024**2

    def _run(self) -> None:
        while not self._stop.is_set():
            value = self.current_mb()
            with self._lock:
                if value > self._peak:
                    self._peak = value
            self._stop.wait(self._interval)

    def start(self) -> "MemorySampler":
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="memory-sampler", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        value = self.current_mb()  # one last reading
        with self._lock:
            self._peak = max(self._peak, value)

    def reset_peak(self) -> None:
        """Restart the peak from the memory in use right now (call before each task)."""
        with self._lock:
            self._peak = self.current_mb()

    @property
    def peak_mb(self) -> float:
        with self._lock:
            return self._peak

    def __enter__(self) -> "MemorySampler":
        return self.start()

    def __exit__(self, *exc_info) -> None:
        self.stop()


def classify_error(exc: BaseException) -> str:
    """'memory_error' for any out-of-memory failure (Python MemoryError, Java OutOfMemoryError), else 'error'."""
    if isinstance(exc, MemoryError):
        return "memory_error"
    text = f"{type(exc).__name__} {exc}"
    markers = ("OutOfMemoryError", "Java heap space", "GC overhead limit", "Unable to allocate", "Cannot allocate memory", "std::bad_alloc")
    return "memory_error" if any(marker in text for marker in markers) else "error"


@dataclass
class TaskRun:
    status: str
    times: list[float]
    peak_rss_mb: float | None
    result: list | None
    error: str = ""


def run_task(fn: Callable[[], list], repeats: int, sampler: MemorySampler | None) -> TaskRun:
    """Run ``fn`` ``repeats`` times; stop at the first failure and report what happened.

    The returned ``result`` is the answer of the LAST successful run (all runs must give the same answer; the orchestrator
    compares engines, and the unit tests check that repeats do not change the result).
    """
    times: list[float] = []
    result: list | None = None
    if sampler is not None:
        sampler.reset_peak()
    for _ in range(max(1, repeats)):
        started = time.perf_counter()
        try:
            result = fn()
        except BaseException as exc:  # noqa: BLE001 - a benchmark must record any failure, including MemoryError
            if isinstance(exc, KeyboardInterrupt):
                raise
            message = " | ".join(line.strip() for line in str(exc).splitlines() if line.strip())[:300] or type(exc).__name__
            return TaskRun(classify_error(exc), times, sampler.peak_mb if sampler else None, None, f"{type(exc).__name__}: {message}")
        times.append(time.perf_counter() - started)
    return TaskRun(STATUS_OK, times, sampler.peak_mb if sampler else None, result)
