"""SQL Server connection helpers (pyodbc).

``pyodbc`` is imported lazily so the pure functions here (connection-string
building, error explanation) can be unit-tested on machines without it.
"""
from __future__ import annotations

import contextlib
import re
from typing import Iterator, Sequence

PREFERRED_DRIVERS = ("ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


class DatabaseConnectionError(RuntimeError):
    """Raised with a human-readable explanation and a likely fix."""


def list_drivers() -> list[str]:
    import pyodbc

    return list(pyodbc.drivers())


def resolve_driver(configured: str, available: Sequence[str]) -> str:
    """Use the configured driver if installed, otherwise the newest supported one."""
    if configured in available:
        return configured
    for candidate in PREFERRED_DRIVERS:
        if candidate in available:
            return candidate
    installed = ", ".join(available) if available else "none"
    raise DatabaseConnectionError(
        "No supported SQL Server ODBC driver found "
        f"(installed ODBC drivers: {installed}). "
        "Install 'Microsoft ODBC Driver 18 for SQL Server'."
    )


def _odbc_value(value: str) -> str:
    """Brace-escape values containing characters that are special in ODBC strings."""
    if any(ch in value for ch in ";{}"):
        return "{" + value.replace("}", "}}") + "}"
    return value


def build_connection_string(settings, database: str | None = None, driver: str | None = None) -> str:
    cfg = settings.require("sqlserver")
    driver = driver or cfg["driver"]
    parts = [
        f"DRIVER={{{driver}}}",
        f"SERVER={cfg['server']}",
        f"DATABASE={database or cfg['database']}",
    ]
    if str(cfg.get("auth", "windows")).lower() == "sql":
        parts.append(f"UID={_odbc_value(str(cfg.get('username', '')))}")
        parts.append(f"PWD={_odbc_value(str(cfg.get('password', '')))}")
    else:
        parts.append("Trusted_Connection=yes")
    parts.append("Encrypt=" + ("yes" if cfg.get("encrypt", True) else "no"))
    parts.append("TrustServerCertificate=" + ("yes" if cfg.get("trust_server_certificate", True) else "no"))
    return ";".join(parts) + ";"


def explain_db_error(exc: BaseException) -> str:
    """Append a likely fix to a raw ODBC error message."""
    message = str(exc)
    if "\nHint: " in message:  # already explained (e.g. by connect()); do not append a second hint
        return message
    low = message.lower()
    hint = None
    if "certificate" in low or "ssl provider" in low:
        hint = "Set trust_server_certificate = true in config/settings.toml (ODBC Driver 18 encrypts by default)."
    elif "login failed" in low or "28000" in low:
        hint = (
            "Authentication problem. With auth = 'windows', your Windows user needs a SQL Server login "
            "(during setup click 'Add Current User' as administrator, or add it in SSMS). "
            "With auth = 'sql', check username/password and that mixed-mode authentication is enabled."
        )
    elif "cannot open database" in low:
        hint = "The ElectricityBilling database does not exist yet; Phase 2 creates it (sql/01_create_database.sql)."
    elif "data source name not found" in low or "im002" in low:
        hint = "ODBC driver name mismatch. Compare sqlserver.driver in settings.toml with the installed drivers."
    elif any(s in low for s in ("login timeout", "network-related", "could not open a connection", "08001", "hyt00")):
        hint = (
            "Cannot reach the server. Check the instance name in sqlserver.server (default 'localhost\\SQLEXPRESS'), "
            "that the 'SQL Server (SQLEXPRESS)' service is running (services.msc), and try '.\\SQLEXPRESS'."
        )
    return message if hint is None else f"{message}\nHint: {hint}"


def connect(settings, database: str | None = None, autocommit: bool = False):
    """Open a pyodbc connection using the settings, with a friendly error on failure."""
    import pyodbc

    driver = resolve_driver(settings.require("sqlserver.driver"), pyodbc.drivers())
    conn_str = build_connection_string(settings, database=database, driver=driver)
    timeout = int(settings.get("sqlserver.login_timeout_seconds", 5))
    try:
        return pyodbc.connect(conn_str, autocommit=autocommit, timeout=timeout)
    except pyodbc.Error as exc:
        raise DatabaseConnectionError(explain_db_error(exc)) from exc


@contextlib.contextmanager
def connection(settings, database: str | None = None, autocommit: bool = False) -> Iterator:
    conn = connect(settings, database=database, autocommit=autocommit)
    try:
        yield conn
    finally:
        conn.close()


def quote_identifier(name: str) -> str:
    """Validate and bracket-quote an identifier (identifiers cannot be query parameters)."""
    if not _IDENTIFIER_RE.match(name):
        raise ValueError(f"Unsafe SQL identifier: {name!r}")
    return f"[{name}]"
