"""Environment helpers: Java detection, Windows/Hadoop setup, path sanity checks."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

# Spark 4.1 documents support for Java 17 and 21 only.
SUPPORTED_JAVA_MAJORS = (17, 21)

_VERSION_RE = re.compile(r'version "(\d+)(?:\.(\d+))?')


@dataclass(frozen=True)
class JavaInfo:
    executable: str | None
    version_line: str | None
    major: int | None
    java_home: str | None

    @property
    def found(self) -> bool:
        return self.executable is not None


def parse_java_major(output: str) -> int | None:
    """Extract the major version from `java -version` output ("1.8.0_x" -> 8)."""
    match = _VERSION_RE.search(output)
    if not match:
        return None
    major = int(match.group(1))
    if major == 1 and match.group(2):
        major = int(match.group(2))
    return major


def _version_line(output: str) -> str | None:
    # The JVM may print extra lines first (e.g. "Picked up JAVA_TOOL_OPTIONS ...").
    for line in output.splitlines():
        if 'version "' in line:
            return line.strip()
    return None


def find_java(timeout: int = 20) -> JavaInfo:
    """Locate java via JAVA_HOME, then PATH, and read its version."""
    java_home = os.environ.get("JAVA_HOME")
    exe_name = "java.exe" if sys.platform == "win32" else "java"
    candidates: list[Path] = []
    if java_home:
        candidates.append(Path(java_home) / "bin" / exe_name)
    on_path = shutil.which("java")
    if on_path:
        candidates.append(Path(on_path))
    for candidate in candidates:
        if not candidate.exists():
            continue
        try:
            proc = subprocess.run(
                [str(candidate), "-version"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        output = (proc.stderr or "") + "\n" + (proc.stdout or "")
        return JavaInfo(str(candidate), _version_line(output), parse_java_major(output), java_home)
    return JavaInfo(None, None, None, java_home)


def path_warnings(named_paths: dict[str, str]) -> list[str]:
    """Names of paths containing non-ASCII characters or spaces.

    Spark's launcher scripts and Python workers are most reliable on plain ASCII
    paths without spaces, which matters on Windows accounts with Persian user names.
    """
    problems = []
    for name, value in named_paths.items():
        if not value.isascii():
            problems.append(f"{name} contains non-ASCII characters: {value}")
        elif " " in value:
            problems.append(f"{name} contains a space: {value}")
    return problems


def bundled_hadoop_version() -> str | None:
    """Hadoop version bundled inside the installed PySpark (decides which winutils to use)."""
    try:
        import pyspark
    except ImportError:
        return None
    jars = Path(pyspark.__file__).resolve().parent / "jars"
    for jar in sorted(jars.glob("hadoop-client-api-*.jar")):
        match = re.search(r"hadoop-client-api-(\d+(?:\.\d+)+)", jar.name)
        if match:
            return match.group(1)
    return None


def find_hadoop_home(vendor_dir: Path) -> Path | None:
    """Return a directory containing bin/winutils.exe: $HADOOP_HOME first, then vendor/hadoop."""
    candidates: list[Path] = []
    env_home = os.environ.get("HADOOP_HOME")
    if env_home:
        candidates.append(Path(env_home))
    candidates.append(Path(vendor_dir) / "hadoop")
    for candidate in candidates:
        if (candidate / "bin" / "winutils.exe").exists():
            return candidate
    return None


def _prepend_to_path(directory: Path) -> None:
    current = os.environ.get("PATH", "")
    entries = current.split(os.pathsep) if current else []
    if str(directory) not in entries:
        os.environ["PATH"] = str(directory) + os.pathsep + current


def prepare_environment(settings) -> dict[str, str]:
    """Set the environment variables Spark needs. Returns what was set (for logging).

    - PYSPARK_PYTHON / PYSPARK_DRIVER_PYTHON: use this venv's interpreter for Python workers.
    - SPARK_LOCAL_IP: bind to loopback so Spark starts with no network connection.
    - HADOOP_HOME + PATH (Windows): use vendor/hadoop if winutils.exe lives there.
    """
    changes: dict[str, str] = {}

    def setenv(key: str, value: str) -> None:
        os.environ[key] = value
        changes[key] = value

    setenv("PYSPARK_PYTHON", sys.executable)
    setenv("PYSPARK_DRIVER_PYTHON", sys.executable)
    setenv("SPARK_LOCAL_IP", str(settings.get("spark.local_ip", "127.0.0.1")))

    if sys.platform == "win32":
        home = find_hadoop_home(settings.path("paths.vendor_dir"))
        if home is not None:
            if os.environ.get("HADOOP_HOME") != str(home):
                setenv("HADOOP_HOME", str(home))
            _prepend_to_path(home / "bin")
    return changes


def jdbc_jar(settings) -> Path | None:
    """First jar matching sqlserver.jdbc.jar_glob (relative to the project root), if any."""
    pattern = str(settings.get("sqlserver.jdbc.jar_glob", "vendor/mssql-jdbc*.jar"))
    matches = sorted(settings.root.glob(pattern))
    return matches[0] if matches else None


def iter_missing_modules(modules: Iterable[str]) -> list[str]:
    import importlib.util

    return [m for m in modules if importlib.util.find_spec(m) is None]
