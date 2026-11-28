"""Phase 8: the start window, and ``main()`` used by scripts/run_app.py, customer_app.py and admin_app.py.

The launcher shows what is ready (database, analytics results, Parquet files, benchmark, font) and opens the customer
window or the admin dashboard as separate windows of the same program. A window is disabled only when it cannot work at
all (no database); a missing analytics run or benchmark is a hint, not a block.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

from billing_app.app import health
from billing_app.gui.theme import COLORS, Theme, create_root, fit_geometry
from billing_app.gui.widgets import RtlButton, RtlLabel, section, t

DOT = {health.OK: ("●", COLORS["good"]), health.WARN: ("●", COLORS["warn"]), health.FAIL: ("●", COLORS["bad"])}


class Launcher:
    def __init__(self, root, theme: Theme, settings, health_runner: Callable = health.run_all) -> None:
        self.root, self.theme, self.settings, self.health_runner = root, theme, settings, health_runner
        self.items: list[health.HealthItem] = []
        self._build()
        root.after(50, self.refresh)

    def _build(self) -> None:
        theme = self.theme
        header = tk.Frame(self.root, bg=COLORS["header"], padx=24, pady=18)
        header.pack(fill="x")
        RtlLabel(header, theme, "سامانه‌ی تحلیل قبض برق", size=theme.size + 10, bold=True, fg=COLORS["header_text"], bg=COLORS["header"]).pack(fill="x")
        RtlLabel(header, theme, "پایگاه داده‌ی SQL Server، تحلیل با Spark، و داشبورد فارسی — کاملاً آفلاین", fg="#c9d6e6", bg=COLORS["header"]).pack(fill="x")

        body = ttk.Frame(self.root, padding=24)
        body.pack(fill="both", expand=True)
        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(0, 18))
        self.customer_button = RtlButton(buttons, "ورود مشتری — مشاهده‌ی قبض‌ها", self.open_customer, accent=True)
        self.customer_button.pack(side="right", fill="x", expand=True, padx=(0, 8), ipady=10)
        self.admin_button = RtlButton(buttons, "داشبورد مدیر — تحلیل مصرف", self.open_admin, accent=True)
        self.admin_button.pack(side="right", fill="x", expand=True, padx=(8, 0), ipady=10)

        box = section(body, theme, "وضعیت سامانه")
        box.pack(fill="both", expand=True)
        self.rows: dict[str, tuple[RtlLabel, RtlLabel, RtlLabel]] = {}
        grid = tk.Frame(box, bg=COLORS["card"])
        grid.pack(fill="both", expand=True)
        grid.columnconfigure(0, weight=1)
        for row, key in enumerate(("database", "analytics", "parquet", "benchmark", "fonts")):
            dot = RtlLabel(grid, theme, "●", bg=COLORS["card"], fg=COLORS["muted"])
            title = RtlLabel(grid, theme, "", bold=True, bg=COLORS["card"])
            detail = RtlLabel(grid, theme, "", bg=COLORS["card"], wraplength=640)
            dot.grid(row=row * 2, column=2, sticky="e", padx=(8, 0), pady=(8, 0))
            title.grid(row=row * 2, column=1, sticky="e", padx=(8, 0), pady=(8, 0))
            detail.grid(row=row * 2, column=0, sticky="ew", pady=(8, 0))
            hint = RtlLabel(grid, theme, "", size=theme.size - 1, fg=COLORS["muted"], bg=COLORS["card"], wraplength=640)
            hint.grid(row=row * 2 + 1, column=0, columnspan=3, sticky="ew")
            self.rows[key] = (dot, title, detail)
            self.rows[key + ":hint"] = (hint, hint, hint)

        footer = ttk.Frame(body)
        footer.pack(fill="x", pady=(14, 0))
        RtlButton(footer, "خروج", self.root.destroy).pack(side="left")
        RtlButton(footer, "بررسی دوباره", self.refresh).pack(side="right")

    def refresh(self) -> None:
        try:
            items, conn = self.health_runner(self.settings)
        except Exception as exc:  # noqa: BLE001 - the launcher must always open
            items, conn = [health.HealthItem("database", health.FAIL, "بررسی وضعیت", f"بررسی ناموفق بود: {type(exc).__name__}")], None
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        self.items = items
        for item in items:
            if item.key not in self.rows:
                continue
            dot, title, detail = self.rows[item.key]
            symbol, color = DOT[item.status]
            dot.set(symbol, fg=color)
            title.set(item.title)
            detail.set(item.detail)
            self.rows[item.key + ":hint"][0].set(item.hint.replace("\n", "   "))
        database_ok = any(i.key == "database" and i.status != health.FAIL for i in items)
        for button in (self.customer_button, self.admin_button):
            button.state(["!disabled"] if database_ok else ["disabled"])

    def open_customer(self) -> None:
        from billing_app.gui.customer_app import CustomerApp

        top = tk.Toplevel(self.root)
        top.title(t("مشاهده‌ی قبض مشتری"))
        top.geometry(fit_geometry(top, 1180, 780))
        top.configure(bg=COLORS["bg"])
        CustomerApp(top, self.theme, self.settings)

    def open_admin(self) -> None:
        from billing_app.gui.admin_app import AdminApp

        top = tk.Toplevel(self.root)
        top.title(t("داشبورد مدیریت مصرف برق"))
        top.geometry(fit_geometry(top, 1320, 840))
        top.configure(bg=COLORS["bg"])
        AdminApp(top, self.theme, self.settings)


def query_from_args(customer_id=None, bill_id: str = "", payment_id: str = "", meter: str = "", name: str = ""):
    """The lookup the command line asked for (``--id``, ``--bill-id``, ``--name`` ...), or None. Raises SystemExit with a message when invalid."""
    from billing_app.app import customer_service as cs

    if not any((customer_id, bill_id, payment_id, meter, name)):
        return None
    try:
        return cs.parse_lookup(customer_id=str(customer_id or ""), bill_identifier=bill_id or "", payment_identifier=payment_id or "", meter_serial=meter or "", name=name or "")
    except cs.InputError as exc:
        raise SystemExit(f"invalid lookup: {exc}")


def main(kind: str = "launcher", customer_id: int | None = None, query=None) -> int:
    """Open one window. ``kind``: 'launcher', 'customer' or 'admin'. ``query``: a customer lookup to run when the customer window opens."""
    from billing_app.config import load_settings

    settings = load_settings()
    if kind == "customer":
        from billing_app.gui.customer_app import CustomerApp

        root, theme = create_root(settings, "مشاهده‌ی قبض مشتری", "1180x780")
        CustomerApp(root, theme, settings, initial_id=customer_id, initial_query=query)
    elif kind == "admin":
        from billing_app.gui.admin_app import AdminApp

        root, theme = create_root(settings, "داشبورد مدیریت مصرف برق", "1320x840", (1100, 700))
        AdminApp(root, theme, settings)
    else:
        root, theme = create_root(settings, "سامانه‌ی تحلیل قبض برق", "860x640", (760, 560))
        Launcher(root, theme, settings)
    root.mainloop()
    return 0
