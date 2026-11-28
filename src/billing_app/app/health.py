"""Is everything the two windows need in place? One small check per dependency, each returning a plain result.

Used by the launcher (a status panel) and by scripts/check_gui.py. Every check catches its own errors: a missing
database must produce a readable line, never a traceback in front of the user.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

OK, WARN, FAIL = "ok", "warn", "fail"


@dataclass(frozen=True)
class HealthItem:
    key: str
    status: str  # ok | warn | fail
    title: str  # Persian, short
    detail: str  # Persian, one line
    hint: str = ""


def check_database(settings, connect: Callable | None = None) -> tuple[HealthItem, object | None]:
    """Open the database and count customers and bills. Returns (item, open connection or None)."""
    try:
        if connect is None:
            from billing_app.db import connection as db

            connect = lambda: db.connect(settings, database=str(settings.require("sqlserver.database")), autocommit=True)  # noqa: E731
        conn = connect()
        cursor = conn.cursor()
        customers = int(tuple(cursor.execute("SELECT COUNT(*) FROM dbo.customers").fetchone())[0])
        bills = int(tuple(cursor.execute("SELECT COUNT(*) FROM dbo.bills").fetchone())[0])
    except Exception as exc:  # noqa: BLE001
        first_line = str(exc).splitlines()[0][:140] if str(exc) else type(exc).__name__
        return HealthItem("database", FAIL, "پایگاه داده", "اتصال یا خواندن جدول‌ها ناموفق بود.",
                          f"{first_line}\nبرای راه‌اندازی: python scripts/setup_db.py"), None
    from billing_app.app import formatting as fmt

    if customers == 0 or bills == 0:
        return HealthItem("database", WARN, "پایگاه داده", "متصل است اما داده‌ای ندارد.", "python scripts/generate_data.py --reload"), conn
    return HealthItem("database", OK, "پایگاه داده", f"متصل — {fmt.number(customers)} مشترک و {fmt.number(bills)} قبض"), conn


def check_analytics(conn) -> HealthItem:
    from billing_app.app import admin_service as admin
    from billing_app.app import formatting as fmt

    if conn is None:
        return HealthItem("analytics", FAIL, "نتایج تحلیل", "بدون اتصال به پایگاه داده قابل بررسی نیست.")
    try:
        data = admin.AdminRepository(conn).load_all()
    except Exception as exc:  # noqa: BLE001
        return HealthItem("analytics", FAIL, "نتایج تحلیل", f"خواندن ناموفق بود: {type(exc).__name__}")
    if data.missing and not data.has_results:
        return HealthItem("analytics", WARN, "نتایج تحلیل", "جدول‌های تحلیل ساخته نشده‌اند.", "python scripts/setup_db.py ; python scripts/run_analytics.py")
    if not data.has_results:
        return HealthItem("analytics", WARN, "نتایج تحلیل", "هنوز تحلیلی اجرا نشده است.", "python scripts/run_analytics.py")
    return HealthItem("analytics", OK, "نتایج تحلیل", admin.run_summary(data.run).replace("آخرین اجرا: ", "آخرین اجرا ").split("  |  ")[0] + f" — {fmt.number(sum(len(v) for v in data.tables.values()))} ردیف")


def check_parquet(settings) -> HealthItem:
    from billing_app.datagen import export

    directory = Path(settings.path("paths.parquet_dir"))
    if not (directory / "bills").exists():
        return HealthItem("parquet", WARN, "فایل‌های Parquet", "پیدا نشد (فقط برای Spark و محک لازم است).", "python scripts/generate_data.py")
    try:
        manifest = export.read_manifest(directory)
    except (OSError, ValueError):
        return HealthItem("parquet", WARN, "فایل‌های Parquet", "پوشه هست اما manifest.json خوانده نشد.")
    from billing_app.app import formatting as fmt

    return HealthItem("parquet", OK, "فایل‌های Parquet", f"{fmt.number(manifest.get('checksums', {}).get('bills', 0))} قبض")


def check_benchmark(settings) -> HealthItem:
    from billing_app.app import admin_service as admin
    from billing_app.app import formatting as fmt

    path = Path(settings.path("paths.data_dir")) / "benchmark" / "results.json"
    results = admin.load_benchmark(path)
    if results is None:
        return HealthItem("benchmark", WARN, "نتایج محک", "هنوز اجرا نشده (اختیاری).", "python scripts/run_benchmark.py --quick")
    age_days = (time.time() - path.stat().st_mtime) / 86400
    return HealthItem("benchmark", OK, "نتایج محک", f"{fmt.number(len(results.get('measurements', [])))} اندازه‌گیری — {fmt.number(age_days, 0)} روز پیش")


def check_fonts(settings) -> HealthItem:
    directory = Path(settings.path("paths.fonts_dir"))
    files = sorted(directory.glob("*.ttf")) + sorted(directory.glob("*.otf")) if directory.exists() else []
    if not files:
        return HealthItem("fonts", WARN, "فونت وزیرمتن", "فایلی در assets/fonts نیست؛ از فونت پیش‌فرض ویندوز استفاده می‌شود.", "Vazirmatn-Regular.ttf را در assets/fonts بگذارید.")
    return HealthItem("fonts", OK, "فونت وزیرمتن", f"{len(files)} فایل")


def run_all(settings, connect: Callable | None = None) -> tuple[list[HealthItem], object | None]:
    """Every check, in the order the launcher shows them. The open connection (if any) is returned so the caller can reuse or close it."""
    database, conn = check_database(settings, connect)
    items = [database, check_analytics(conn), check_parquet(settings), check_benchmark(settings), check_fonts(settings)]
    return items, conn
