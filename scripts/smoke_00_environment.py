"""Phase 1, check 0: is this machine set up correctly?

Looks at Python, packages, Java, Windows/Hadoop helpers, ODBC drivers, memory,
disk and fonts. It does NOT start Spark or log in to SQL Server.

    python scripts/smoke_00_environment.py
"""
import _bootstrap  # noqa: F401  (adds src/ to sys.path)

import importlib.metadata as md
import importlib.util
import os
import platform
import shutil
import struct
import sys
import tempfile

from billing_app.config import LOCAL_SETTINGS_FILE, PROJECT_ROOT, load_settings
from billing_app.utils import env
from billing_app.utils.smoke import Report, Status

REQUIRED_PACKAGES = [  # (import name, pip name)
    ("pyspark", "pyspark"),
    ("pandas", "pandas"),
    ("numpy", "numpy"),
    ("pyarrow", "pyarrow"),
    ("matplotlib", "matplotlib"),
    ("faker", "Faker"),
    ("pyodbc", "pyodbc"),
    ("jdatetime", "jdatetime"),
    ("arabic_reshaper", "arabic-reshaper"),
    ("bidi", "python-bidi"),
    ("psutil", "psutil"),
]


def check_python(r: Report) -> None:
    v = sys.version_info
    bits = struct.calcsize("P") * 8
    text = f"{v.major}.{v.minor}.{v.micro} ({platform.python_implementation()}, {bits}-bit) on {platform.system()} {platform.release()}"
    if v < (3, 10):
        r.add("Python", Status.FAIL, text, "PySpark 4.1 needs Python 3.10 or newer. This project is verified on Python 3.14.")
    elif bits != 64:
        r.add("Python", Status.FAIL, text, "Install the 64-bit Python.")
    elif v >= (3, 15):
        r.add("Python", Status.WARN, text, "Newer than the version this project is verified on (3.14): some packages may lack binary wheels.")
    else:
        r.add("Python", Status.PASS, text)
    in_venv = sys.prefix != sys.base_prefix
    r.add(
        "Virtual environment",
        Status.PASS if in_venv else Status.WARN,
        sys.prefix,
        "" if in_venv else "Not inside a venv. Recommended: python -m venv .venv, then activate it.",
    )


def check_tkinter(r: Report) -> None:
    try:
        import tkinter

        tcl = tkinter.Tcl()
        r.add("Tkinter", Status.PASS, f"Tcl/Tk {tcl.eval('info patchlevel')}")
    except Exception as exc:  # ImportError or TclError
        r.add(
            "Tkinter",
            Status.FAIL,
            str(exc),
            "Windows: re-run the Python installer > Modify > tick 'tcl/tk and IDLE'.\nLinux: install python3-tk.",
        )


def check_packages(r: Report) -> None:
    for module, dist in REQUIRED_PACKAGES:
        if importlib.util.find_spec(module) is None:
            r.add(f"Package {dist}", Status.FAIL, "not installed", "pip install -r requirements.txt")
            continue
        try:
            version = md.version(dist)
        except md.PackageNotFoundError:
            version = "?"
        status, hint = Status.PASS, ""
        if dist == "pandas" and version.split(".")[0].isdigit() and int(version.split(".")[0]) >= 3:
            status = Status.WARN
            hint = "pandas 3.x has not been verified with PySpark in this project; requirements.txt caps pandas below 3."
        r.add(f"Package {dist}", status, version, hint)


def check_matplotlib_layout(r: Report) -> None:
    if importlib.util.find_spec("matplotlib") is None:
        return
    from billing_app.gui import rtl

    if rtl.matplotlib_native_layout():
        r.add("Matplotlib Persian layout", Status.PASS, "built-in (libraqm): raw Persian text works")
    else:
        r.add(
            "Matplotlib Persian layout",
            Status.WARN,
            "this Matplotlib has no built-in Persian layout",
            'Upgrade with: pip install -U "matplotlib>=3.11". Until then charts use the reshape + bidi fallback.',
        )


def check_java(r: Report) -> None:
    java = env.find_java()
    if not java.found:
        r.add(
            "Java",
            Status.FAIL,
            "java not found (neither JAVA_HOME nor PATH)",
            "Install a JDK 17 or 21 (e.g. Eclipse Temurin) and tick 'Set JAVA_HOME' in its installer.\n"
            "Then open a NEW terminal so the variable is picked up.",
        )
        return
    supported = java.major in env.SUPPORTED_JAVA_MAJORS
    r.add(
        "Java",
        Status.PASS if supported else Status.WARN,
        f"{java.version_line or 'version unknown'} [{java.executable}]",
        "" if supported else f"Spark 4.1 documents Java 17 and 21; Java {java.major} may fail. Install Java 17 or 21.",
    )
    if java.java_home and os.path.isdir(java.java_home):
        r.add("JAVA_HOME", Status.PASS, java.java_home)
    else:
        r.add("JAVA_HOME", Status.WARN, "not set or invalid", "Spark will fall back to 'java' on PATH. Setting JAVA_HOME is more reliable.")


def check_hadoop(r: Report, settings) -> None:
    if sys.platform != "win32":
        r.add("Hadoop winutils", Status.INFO, "not Windows - not needed")
        return
    hadoop_version = env.bundled_hadoop_version()
    home = env.find_hadoop_home(settings.path("paths.vendor_dir"))
    if home is None:
        r.add(
            "Hadoop winutils",
            Status.WARN,
            f"winutils.exe not found (PySpark bundles Hadoop {hadoop_version or '?'})",
            "Spark's Hadoop layer needs winutils.exe + hadoop.dll on Windows for local file output.\n"
            f"On an online machine download the folder closest to Hadoop {hadoop_version or '3.4.x'} from\n"
            "github.com/cdarlint/winutils and copy its bin/ folder to vendor/hadoop/bin/ (or set HADOOP_HOME).",
        )
        return
    dll_ok = (home / "bin" / "hadoop.dll").exists()
    r.add(
        "Hadoop winutils",
        Status.PASS if dll_ok else Status.WARN,
        f"{home} (PySpark bundles Hadoop {hadoop_version or '?'})",
        "" if dll_ok else "hadoop.dll is missing next to winutils.exe; copy it into the same bin/ folder.",
    )


def check_odbc(r: Report) -> None:
    if importlib.util.find_spec("pyodbc") is None:
        r.add("ODBC drivers", Status.SKIP, "pyodbc not installed")
        return
    import pyodbc

    sql_drivers = [d for d in pyodbc.drivers() if "SQL Server" in d]
    if not sql_drivers:
        r.add("ODBC drivers", Status.FAIL, "no SQL Server ODBC driver installed", "Install 'Microsoft ODBC Driver 18 for SQL Server'.")
    elif "ODBC Driver 18 for SQL Server" in sql_drivers or "ODBC Driver 17 for SQL Server" in sql_drivers:
        r.add("ODBC drivers", Status.PASS, ", ".join(sql_drivers))
    else:
        r.add("ODBC drivers", Status.WARN, ", ".join(sql_drivers), "Only legacy drivers found; install 'Microsoft ODBC Driver 18 for SQL Server'.")


def check_resources(r: Report, settings) -> None:
    cpus = os.cpu_count() or 0
    r.add("CPU cores", Status.INFO, str(cpus))
    if importlib.util.find_spec("psutil") is not None:
        import psutil

        ram_gb = psutil.virtual_memory().total / 1024**3
        if ram_gb >= 16:
            r.add("RAM", Status.PASS, f"{ram_gb:.1f} GB")
        elif ram_gb >= 8:
            r.add("RAM", Status.WARN, f"{ram_gb:.1f} GB", "Fine for 100K-1M rows. For the 5M benchmark keep spark.driver_memory modest (e.g. 3g).")
        else:
            r.add("RAM", Status.WARN, f"{ram_gb:.1f} GB", "Low. Use at most 1M rows and spark.driver_memory = '2g'.")
    free_gb = shutil.disk_usage(settings.path("paths.data_dir")).free / 1024**3
    r.add("Free disk space", Status.PASS if free_gb >= 10 else Status.WARN, f"{free_gb:.1f} GB", "" if free_gb >= 10 else "Plan for about 10 GB (database + Parquet + Spark temp files).")


def check_paths(r: Report) -> None:
    problems = env.path_warnings(
        {"Project folder": str(PROJECT_ROOT), "Python executable": sys.executable, "Temp folder": tempfile.gettempdir()}
    )
    if problems:
        r.add(
            "Plain ASCII paths",
            Status.WARN,
            f"{len(problems)} path(s) need attention",
            "\n".join(problems) + "\nSpark is most reliable on ASCII paths without spaces (e.g. C:\\projects\\electricity-bigdata).\n"
            "If the Windows user name is Persian, point TEMP/TMP to an ASCII folder such as C:\\temp.",
        )
    else:
        r.add("Plain ASCII paths", Status.PASS, "project, Python and temp folders are plain ASCII")


def check_assets(r: Report, settings) -> None:
    fonts = sorted(p.name for p in settings.path("paths.fonts_dir").glob("*.ttf"))
    if fonts:
        r.add("Vazirmatn / project fonts", Status.PASS, ", ".join(fonts))
    else:
        r.add("Vazirmatn / project fonts", Status.WARN, "no .ttf in assets/fonts", "Optional but recommended: add the static Vazirmatn-Regular.ttf and -Bold.ttf. Tahoma/Segoe UI are used meanwhile.")
    jar = env.jdbc_jar(settings)
    r.add("mssql-jdbc jar", Status.INFO, str(jar.name) if jar else "not present (only needed for the optional Spark JDBC demo)")
    r.add("Local settings override", Status.INFO, "config/settings.local.toml found" if LOCAL_SETTINGS_FILE.exists() else "none (using defaults)")


def main() -> int:
    r = Report("Phase 1 - environment check")
    settings = load_settings()
    check_python(r)
    check_tkinter(r)
    check_packages(r)
    check_matplotlib_layout(r)
    check_java(r)
    check_hadoop(r, settings)
    check_odbc(r)
    check_resources(r, settings)
    check_paths(r)
    check_assets(r, settings)
    code = r.finish()
    if code == 0:
        print("Next: python scripts/smoke_01_spark.py")
    return code


if __name__ == "__main__":
    sys.exit(main())
