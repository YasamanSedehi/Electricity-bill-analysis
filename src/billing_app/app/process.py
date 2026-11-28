"""Run one of the project's scripts as a separate process and hand its output to the GUI line by line.

Why a separate process: the analytics job starts a JVM, uses gigabytes and runs for minutes. Inside the GUI process it
would freeze the window (and a crash would take the dashboard with it). As a child process the window stays alive,
shows the live output, and can stop the job.

The class has no Tk in it: a reader thread puts lines on a queue and the GUI calls ``drain()`` from a Tk ``after`` timer.
"""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
_DONE = object()


def kill_process_tree(proc: subprocess.Popen) -> None:
    """Kill a process and everything it started. Killing only the parent would leave Spark's JVM running."""
    try:
        import psutil

        parent = psutil.Process(proc.pid)
        for child in parent.children(recursive=True):
            try:
                child.kill()
            except psutil.Error:
                pass
        parent.kill()
    except Exception:  # noqa: BLE001 - psutil missing or the process already ended
        try:
            proc.kill()
        except OSError:
            pass


class ProcessRunner:
    def __init__(self, command: list[str], cwd: Path | None = None) -> None:
        self.command = command
        self.cwd = cwd or PROJECT_ROOT
        self._queue: queue.Queue = queue.Queue()
        self._proc: subprocess.Popen | None = None
        self._finished = False
        self._stopped = False

    def start(self) -> None:
        if self._proc is not None:
            raise RuntimeError("this runner was already started")
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console window flashing up on Windows
        self._proc = subprocess.Popen(
            self.command, cwd=self.cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", bufsize=1, creationflags=flags,
        )
        threading.Thread(target=self._read, name="process-reader", daemon=True).start()

    def _read(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        for line in self._proc.stdout:
            self._queue.put(line.rstrip("\r\n"))
        self._proc.stdout.close()  # release the pipe: a GUI may start many jobs in one session
        self._proc.wait()
        self._queue.put(_DONE)

    def drain(self) -> list[str]:
        """All lines that arrived since the last call (never blocks). After the process ends ``finished`` becomes True."""
        lines: list[str] = []
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                return lines
            if item is _DONE:
                self._finished = True
            else:
                lines.append(item)

    @property
    def started(self) -> bool:
        return self._proc is not None

    @property
    def finished(self) -> bool:
        return self._finished

    @property
    def running(self) -> bool:
        return self.started and not self._finished

    @property
    def returncode(self) -> int | None:
        return None if self._proc is None else self._proc.poll()

    @property
    def stopped_by_user(self) -> bool:
        return self._stopped

    def stop(self) -> None:
        """Stop the job and everything it started (the Spark JVM is a child of the script)."""
        if self._proc is None or self._proc.poll() is not None:
            return
        self._stopped = True
        kill_process_tree(self._proc)


def script_command(script: str, *args: str) -> list[str]:
    """[python, -u, scripts/<script>, args...] using the interpreter that runs the GUI (the project's venv)."""
    return [sys.executable, "-u", str(PROJECT_ROOT / "scripts" / script), *args]
