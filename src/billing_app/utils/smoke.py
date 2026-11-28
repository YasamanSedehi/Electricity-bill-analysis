"""Tiny reporting helper shared by the Phase 1 smoke-test scripts."""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from enum import Enum


class Status(str, Enum):
    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"
    INFO = "INFO"
    SKIP = "SKIP"


@dataclass
class CheckResult:
    name: str
    status: Status
    detail: str = ""
    hint: str = ""


class Timer:
    """Context manager measuring wall-clock seconds."""

    def __enter__(self) -> "Timer":
        self._start = time.perf_counter()
        self.seconds = 0.0
        return self

    def __exit__(self, *exc_info) -> None:
        self.seconds = time.perf_counter() - self._start


def short_error(exc: BaseException, limit: int = 450) -> str:
    """First meaningful lines of an exception (Py4J errors are huge Java stack traces)."""
    lines = [ln.strip() for ln in str(exc).splitlines() if ln.strip()]
    text = " | ".join(lines[:4]) if lines else exc.__class__.__name__
    return text if len(text) <= limit else text[: limit - 3] + "..."


class Report:
    """Collects check results and prints them as they happen (ASCII only)."""

    def __init__(self, title: str) -> None:
        # Never crash on a console that cannot print a character.
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(errors="replace")
        self.title = title
        self.results: list[CheckResult] = []
        print(f"\n=== {title} ===")

    def add(self, name: str, status: Status, detail: str = "", hint: str = "") -> CheckResult:
        result = CheckResult(name, status, detail, hint)
        self.results.append(result)
        line = f"[{status.value}] {name}"
        if detail:
            line += f" - {detail}"
        print(line)
        for hint_line in hint.splitlines():
            print(f"       -> {hint_line}")
        return result

    def count(self, status: Status) -> int:
        return sum(1 for r in self.results if r.status is status)

    @property
    def has_failures(self) -> bool:
        return self.count(Status.FAIL) > 0

    def finish(self) -> int:
        """Print the summary line and return a process exit code (1 if any FAIL)."""
        print(
            f"--- {self.title}: {self.count(Status.PASS)} passed, "
            f"{self.count(Status.WARN)} warnings, {self.count(Status.FAIL)} failed ---"
        )
        return 1 if self.has_failures else 0
