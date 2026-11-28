"""Phase 6: the customer window.

The customer identifies themselves with what is printed on their bill: the bill identifier (شناسه قبض), the payment
identifier (شناسه پرداخت), the customer ID, the meter number, or their name (optionally narrowed by province). Any one
unique identifier is enough; several values must all belong to the same customer, so a name plus a bill identifier also
verifies that they match. If a name matches several people the window lists them and the customer picks themselves.
Then they see their usage, the full bill with every charge, and the payment details; a chart; and a calculator.

The window is READ-ONLY (SELECTs only). The page below the form scrolls (scroll bar, mouse wheel, PageUp/PageDown), so
nothing is out of reach on a small screen. All data logic is in app/customer_service.py, which has its own tests.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from billing_app.app import customer_service as cs
from billing_app.app import formatting as fmt
from billing_app.gui import figures
from billing_app.gui.theme import COLORS, STATUS_BG, STATUS_FG, Theme, fit_geometry
from billing_app.gui.widgets import (ChartFrame, Column, DataTable, InfoGrid, RtlButton, RtlLabel, ScrollFrame, StatusBar, add_tabs_rtl, section, t)

NOT_FOUND = ".مشترکی با این مشخصات پیدا نشد"
NOT_FOUND_COMBINED = ".مشترکی پیدا نشد که همه‌ی این مشخصات را با هم داشته باشد. هر مقدار را جدا امتحان کنید یا املا را بررسی کنید"
DB_DOWN = ".اتصال به پایگاه داده برقرار نشد"
READY = ".مشخصات قبض خود را وارد کنید و «جستجو» را بزنید"
ALL_PROVINCES = "همه‌ی استان‌ها"
FIELD_LABELS = (("bill", "شناسه‌ی قبض"), ("payment", "شناسه‌ی پرداخت"), ("customer", "شناسه‌ی مشتری"), ("meter", "شماره‌ی کنتور"))


class MultiInfoGrid:
    """Several InfoGrids side by side that behave as one list of label/value rows (the customer card)."""

    def __init__(self, parent, theme: Theme, columns: list[list[str]], wraps: list[int]) -> None:
        self.frame = tk.Frame(parent, bg=COLORS["card"])
        self.grids = []
        for labels, wrap in zip(columns, wraps):
            grid = InfoGrid(self.frame, theme, labels, value_wrap=wrap)
            grid.pack(side="right", fill="both", expand=True, padx=8, anchor="n")  # the first column is the rightmost
            self.grids.append(grid)

    @property
    def _values(self) -> list[RtlLabel]:
        return [label for grid in self.grids for label in grid._values]

    def set_values(self, values: list[str]) -> None:
        start = 0
        for grid in self.grids:
            count = len(grid._values)
            grid.set_values(values[start:start + count])
            start += count

    def clear(self) -> None:
        for grid in self.grids:
            grid.clear()

    def pack(self, **options) -> None:
        self.frame.pack(**options)


class CustomerApp:
    """Builds the customer screen inside ``parent`` (a Tk root or a Toplevel).

    ``repo`` can be passed in (the admin dashboard shares its own); otherwise the window connects by itself a moment after it opens.
    ``initial_id`` / ``initial_query`` run a lookup as soon as the window is ready (used when the admin opens a customer)."""

    def __init__(self, parent, theme: Theme, settings, repo: cs.CustomerRepository | None = None, initial_id: int | None = None,
                 initial_query: cs.LookupQuery | None = None) -> None:
        self.parent, self.theme, self.settings = parent, theme, settings
        self._repo = repo
        self._owns_connection = repo is None
        self._conn = None
        self._info: cs.CustomerInfo | None = None
        self._bills: list[cs.BillRecord] = []  # newest first, as shown in the table
        self._candidates: list[cs.CustomerInfo] = []
        self._provinces: list[str] = []
        self._samples: list[cs.CustomerInfo] = []
        self._sample_pos = 0
        self._name_only_allowed = False
        self._build()
        parent.protocol("WM_DELETE_WINDOW", self.close)
        if repo is not None:
            self._load_provinces()
        if initial_id is not None:
            initial_query = cs.LookupQuery(customer_id=int(initial_id))
        if initial_query is not None:
            parent.after(100, lambda: self._run_query(initial_query))
        else:
            self.status.set(READY)
            if repo is None:
                parent.after(150, self._connect_quietly)

    # ------------------------------------------------------------------------------------------ construction
    def _build(self) -> None:
        theme = self.theme
        header = tk.Frame(self.parent, bg=COLORS["header"], padx=18, pady=10)
        header.pack(fill="x")
        RtlLabel(header, theme, "سامانه‌ی مشاهده‌ی قبض برق", size=theme.size + 6, bold=True, fg=COLORS["header_text"], bg=COLORS["header"]).pack(fill="x")
        RtlLabel(header, theme, "مشخصات روی قبض خود را وارد کنید تا مصرف، مبلغ و وضعیت پرداخت را ببینید", fg="#c9d6e6", bg=COLORS["header"]).pack(fill="x")

        self._build_lookup_form()
        self.status = StatusBar(self.parent, theme)
        self.status.pack(side="bottom", fill="x")
        self._build_candidates()

        self.body = ScrollFrame(self.parent)
        self.body.pack(fill="both", expand=True, padx=(0, 6))
        inner = self.body.inner
        card_box = section(inner, theme, "مشخصات مشترک")
        card_box.pack(fill="x", padx=14, pady=(8, 8))
        self.info_grid = MultiInfoGrid(card_box, theme, [
            ["نام", "شناسه‌ی مشتری", "نوع مشترک", "تعرفه", "شناسه‌ی قبض", "آدرس"],
            ["استان", "شهر", "منطقه", "شرکت توزیع", "اقلیم", "فاز"],
            ["آمپر", "قدرت قراردادی", "نوع کنتور", "شماره‌ی کنتور", "تاریخ نصب", "تعداد خانوار"],
        ], wraps=[300, 240, 220])
        self.info_grid.pack(fill="x")

        notebook = self.notebook = ttk.Notebook(inner)
        notebook.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self.bills_page = ttk.Frame(notebook, padding=8)
        self.chart_page = ttk.Frame(notebook, padding=8)
        self.estimate_page = ttk.Frame(notebook, padding=8)
        add_tabs_rtl(notebook, [("قبض‌ها و جزئیات", self.bills_page), ("نمودار مصرف", self.chart_page), ("محاسبه‌ی قبض", self.estimate_page)])
        self._build_bills_page()
        self.chart = ChartFrame(self.chart_page, width=900, height=560)
        self.chart.pack(fill="both", expand=True)
        self._build_estimate_page()

    def _build_lookup_form(self) -> None:
        theme = self.theme
        box = section(self.parent, theme, "مشخصات خود را وارد کنید")
        box.pack(fill="x", padx=14, pady=(10, 4))
        grid = tk.Frame(box, bg=COLORS["card"])
        grid.pack(fill="x")
        for column in range(4):
            grid.columnconfigure(column, weight=1, uniform="field")
        self.fields = {key: tk.StringVar() for key, _ in FIELD_LABELS}
        self.fields["name"] = tk.StringVar()
        self.entries: dict[str, ttk.Entry] = {}

        def captioned(row: int, column: int, label: str, key: str, span: int = 1, justify: str = "center") -> None:
            cell = tk.Frame(grid, bg=COLORS["card"])
            cell.grid(row=row, column=column, columnspan=span, sticky="ew", padx=6, pady=(0, 6))
            RtlLabel(cell, theme, label, size=theme.size - 1, fg=COLORS["muted"], bg=COLORS["card"]).pack(fill="x")
            entry = ttk.Entry(cell, textvariable=self.fields[key], justify=justify, font=theme.font(11))
            entry.pack(fill="x")
            entry.bind("<Return>", lambda _e: self.search())
            self.entries[key] = entry

        for index, (key, label) in enumerate(FIELD_LABELS):
            captioned(0, 3 - index, label, key)  # the first field is the rightmost
        captioned(1, 2, "نام و نام خانوادگی", "name", span=2, justify="right")

        province_cell = tk.Frame(grid, bg=COLORS["card"])
        province_cell.grid(row=1, column=1, sticky="ew", padx=6, pady=(0, 6))
        RtlLabel(province_cell, theme, "استان (برای محدود کردن جستجوی نام)", size=theme.size - 1, fg=COLORS["muted"], bg=COLORS["card"]).pack(fill="x")
        self.province_box = ttk.Combobox(province_cell, values=[t(ALL_PROVINCES)], state="readonly", justify="right")
        self.province_box.current(0)
        self.province_box.pack(fill="x")

        buttons = tk.Frame(grid, bg=COLORS["card"])
        buttons.grid(row=1, column=0, sticky="sew", padx=6, pady=(0, 6))
        self.search_button = RtlButton(buttons, "جستجو", self.search, accent=True)
        self.search_button.pack(side="right", padx=2)
        RtlButton(buttons, "پاک کردن", self.clear).pack(side="right", padx=2)
        RtlButton(buttons, "مثال", self.load_sample).pack(side="right", padx=2)
        RtlLabel(box, theme, " .اگر چند مشخصه را  با هم بنویسید، همه باید مربوط به یک مشترک باشند"
                , size=theme.size - 1, fg=COLORS["muted"], bg=COLORS["card"], wraplength=1000).pack(fill="x")

    def _build_candidates(self) -> None:
        theme = self.theme
        self.candidates_box = section(self.parent, theme, "چند مشترک پیدا شد؛ خودتان را انتخاب کنید»)")
        self.candidates_hint = RtlLabel(self.candidates_box, theme, "", size=theme.size - 1, fg=COLORS["warn"], bg=COLORS["card"])
        self.candidates_hint.pack(fill="x")
        self.candidate_table = DataTable(self.candidates_box, theme, [
            Column("name", "نام", 150), Column("bill", "شناسه‌ی قبض", 120), Column("id", "شناسه‌ی مشتری", 110), Column("category", "نوع", 80),
            Column("place", "استان / شهر / منطقه", 230), Column("address", "آدرس", 360, stretch=True)], height=5, on_open=self._pick_candidate)
        self.candidate_table.pack(fill="x")
        RtlButton(self.candidates_box, "نمایش قبض‌های مشترک انتخاب‌شده", self._pick_selected, accent=True).pack(anchor="e", pady=(6, 0))
        

    def _build_bills_page(self) -> None:
        theme = self.theme
        tiles = ttk.Frame(self.bills_page)
        tiles.pack(fill="x", pady=(0, 8))
        self.tiles = {}
        for key, title in (("count", "تعداد قبض"), ("avg", "میانگین مصرف"), ("unpaid", "مبلغ پرداخت نشده"), ("overdue", "مبلغ معوق")):
            tile = tk.Frame(tiles, bg=COLORS["card"], highlightbackground=COLORS["border"], highlightthickness=1, padx=12, pady=6)
            tile.pack(side="right", fill="x", expand=True, padx=4)
            RtlLabel(tile, theme, title, size=theme.size - 1, fg=COLORS["muted"], bg=COLORS["card"]).pack(fill="x")
            value = RtlLabel(tile, theme, "—", size=theme.size + 3, bold=True, fg=COLORS["primary_dark"], bg=COLORS["card"])
            value.pack(fill="x")
            self.tiles[key] = value

        table_box = section(self.bills_page, theme, "قبض‌های مشترک (جدیدترین بالا): یک ردیف را انتخاب کنید")
        table_box.pack(fill="x", pady=(0, 8))
        self.bill_table = DataTable(table_box, theme, [
            Column("period", "دوره", 100), Column("kwh", f"مصرف ({fmt.UNIT_KWH})", 125), Column("total", "جمع (ریال)", 120),
            Column("payable", "قابل پرداخت (ریال)", 140), Column("due", "سررسید", 100), Column("status", "وضعیت", 190, stretch=True),
        ], height=12, on_select=self._on_bill_selected)
        for code in STATUS_FG:
            self.bill_table.tag_style(code, fg=STATUS_FG[code])
        self.bill_table.tag_style("OVERDUE", fg=COLORS["bad"], bg=COLORS["bad_bg"])
        self.bill_table.pack(fill="x")

        head = tk.Frame(self.bills_page, bg=COLORS["bg"])
        head.pack(fill="x", pady=(0, 6))
        self.badge = RtlLabel(head, theme, "", bold=True)
        self.badge.pack(side="left", padx=6)
        self.detail_title = RtlLabel(head, theme, ".یک قبض را از جدول انتخاب کنید", bold=True, size=theme.size + 2)
        self.detail_title.pack(side="right", fill="x", expand=True)

        columns = ttk.Frame(self.bills_page)
        columns.pack(fill="x")
        columns.columnconfigure(0, weight=1, uniform="detail")
        columns.columnconfigure(1, weight=1, uniform="detail")
        right = ttk.Frame(columns)
        right.grid(row=0, column=1, sticky="new", padx=(6, 0))
        left = ttk.Frame(columns)
        left.grid(row=0, column=0, sticky="new", padx=(0, 6))

        usage_box = section(right, theme, "مصرف")
        usage_box.pack(fill="x", pady=(0, 8))
        self.detail_grid = InfoGrid(usage_box, theme, [
            "دوره‌ی مصرف", "نوع قرائت", "قرائت قبلی", "قرائت فعلی", f"مصرف دوره ({fmt.UNIT_KWH})", f"میانگین روزانه ({fmt.UNIT_KWH})",
            f"مصرف ۳۰ روزه ({fmt.UNIT_KWH})", "تغییر نسبت به دوره‌ی قبل",
        ], value_wrap=330)
        self.detail_grid.pack(fill="x")

        payment_box = section(right, theme, "پرداخت")
        payment_box.pack(fill="x")
        self.payment_grid = InfoGrid(payment_box, theme, [
            "وضعیت", "مبلغ قابل پرداخت (ریال)", "سررسید پرداخت", "تاریخ پرداخت", "تأخیر در پرداخت", "شناسه‌ی قبض", "شناسه‌ی پرداخت",
        ], value_wrap=330)
        self.payment_grid.pack(fill="x")

        bill_box = section(left, theme, "صورتحساب")
        bill_box.pack(fill="x")
        RtlLabel(bill_box, theme, "پلکان مصرف (بر مبنای ۳۰ روز)", bold=True, bg=COLORS["card"]).pack(fill="x", pady=(0, 2))
        self.tier_table = DataTable(bill_box, theme, [
            Column("tier", "پله", 40), Column("from", "از", 55), Column("to", "تا", 60), Column("rate", "نرخ (ریال)", 80),
            Column("kwh", fmt.UNIT_KWH, 95), Column("amount", "مبلغ (ریال)", 110, stretch=True)], height=5)
        self.tier_table.pack(fill="x")
        self.charge_grid = InfoGrid(bill_box, theme, [
            "مبلغ مصرف", "آبونمان", "هزینه‌ی سوخت", "مالیات بر ارزش افزوده", "عوارض", "بیمه", "جمع دوره", "بستانکاری قبلی", "کسر هزار ریال",
            "مبلغ قابل پرداخت (ریال)",
        ], bold_last=True)
        self.charge_grid.pack(fill="x", pady=(8, 0))
        self.integrity = RtlLabel(bill_box, theme, "", size=theme.size - 1, bg=COLORS["card"], wraplength=420)
        self.integrity.pack(fill="x", pady=(8, 0))

    def _build_estimate_page(self) -> None:
        theme = self.theme
        form_box = section(self.estimate_page, theme, "ورودی‌ها")
        form_box.pack(side="right", fill="y", padx=(0, 10))
        tariff = self._tariff()
        self._category_codes = list(tariff.category_codes) if tariff else ["RESIDENTIAL"]
        names = [tariff.category(c).name_fa for c in self._category_codes] if tariff else ["خانگی"]
        self.est_vars = {k: tk.StringVar() for k in ("previous", "current", "days", "power", "credit")}
        self.est_vars["days"].set(fmt.digits(30))
        self.est_vars["power"].set(fmt.digits(5))
        self.est_vars["credit"].set(fmt.digits(0))
        rows = ttk.Frame(form_box)
        rows.pack(fill="x")
        RtlLabel(rows, theme, "نوع مشترک:", bg=COLORS["card"]).grid(row=0, column=1, sticky="e", pady=4, padx=(8, 0))
        self.est_category = ttk.Combobox(rows, values=[t(n) for n in names], state="readonly", justify="right", width=22)
        self.est_category.current(0)
        self.est_category.grid(row=0, column=0, pady=4)
        for row, (key, label) in enumerate((("previous", "قرائت قبلی"), ("current", "قرائت فعلی"), ("days", "تعداد روز دوره"),
                                            ("power", "قدرت قراردادی (کیلووات)"), ("credit", "بستانکاری قبلی (ریال)")), start=1):
            RtlLabel(rows, theme, label + ":", bg=COLORS["card"]).grid(row=row, column=1, sticky="e", pady=4, padx=(8, 0))
            ttk.Entry(rows, textvariable=self.est_vars[key], justify="center", width=24).grid(row=row, column=0, pady=4)
        RtlButton(form_box, "محاسبه", self.estimate, accent=True).pack(fill="x", pady=(10, 4))
        RtlButton(form_box, "با مشخصات مشترک انتخاب‌شده", self.fill_estimate_from_customer).pack(fill="x")

        result_box = section(self.estimate_page, theme, "نتیجه")
        result_box.pack(side="left", fill="both", expand=True)
        self.est_message = RtlLabel(result_box, theme, ".مقادیر را وارد کنید و «محاسبه» را بزنید", bg=COLORS["card"], wraplength=420)
        self.est_message.pack(fill="x", pady=(0, 6))
        self.est_grid = InfoGrid(result_box, theme, [
            f"مصرف دوره ({fmt.UNIT_KWH})", f"مصرف ۳۰ روزه ({fmt.UNIT_KWH})", "مبلغ مصرف", "آبونمان", "هزینه‌ی سوخت", "مالیات بر ارزش افزوده",
            "عوارض", "بیمه", "جمع دوره", "بستانکاری قبلی", "مبلغ قابل پرداخت (ریال)", "کسر هزار ریال", "بستانکاری انتقالی",
        ], bold_last=False)
        self.est_grid.pack(fill="x")

    # ------------------------------------------------------------------------------------------ data access
    def _tariff(self):
        if self._repo is not None:
            return self._repo.tariff
        from billing_app.domain.tariff import load_tariff

        try:
            return load_tariff()
        except Exception:  # noqa: BLE001
            return None

    def _get_repo(self, quiet: bool = False) -> cs.CustomerRepository | None:
        if self._repo is not None:
            return self._repo
        try:
            from billing_app.db import connection as db
            from billing_app.domain.tariff import load_tariff

            database = str(self.settings.require("sqlserver.database"))
            self._conn = db.connect(self.settings, database=database, autocommit=True)
            self._repo = cs.CustomerRepository(self._conn, load_tariff(), cs.snapshot_date(self.settings))
            self._load_provinces()
            return self._repo
        except Exception as exc:  # noqa: BLE001 - show the real reason; the user can fix settings and press search again
            self.status.set(DB_DOWN, "error")
            if not quiet:
                messagebox.showerror(t("خطا در اتصال"), t(DB_DOWN) + "\n\n" + str(exc))
            return None

    def _connect_quietly(self) -> None:
        """Connect shortly after the window opens, so the province list is ready and a connection problem shows up at once."""
        if self._get_repo(quiet=True) is not None:
            self.status.set(READY)

    def _load_provinces(self) -> None:
        try:
            self._provinces = self._repo.provinces()
        except Exception:  # noqa: BLE001 - the drop-down is a convenience
            self._provinces = []
        self.province_box.configure(values=[t(ALL_PROVINCES)] + [t(p) for p in self._provinces])
        self.province_box.current(0)

    def _chosen_province(self) -> str:
        index = self.province_box.current()
        return self._provinces[index - 1] if 0 < index <= len(self._provinces) else ""

    # ------------------------------------------------------------------------------------------ actions
    def search(self) -> None:
        """Read the form, validate it, and look the customer up."""
        try:
            query = cs.parse_lookup(
                customer_id=self.fields["customer"].get(), bill_identifier=self.fields["bill"].get(), payment_identifier=self.fields["payment"].get(),
                meter_serial=self.fields["meter"].get(), name=self.fields["name"].get(), province=self._chosen_province(),
                name_only_allowed=self._name_only_allowed)
        except cs.InputError as exc:
            self.status.set(str(exc), "error")
            return
        self._run_query(query)

    def _run_query(self, query: cs.LookupQuery) -> None:
        repo = self._get_repo()
        if repo is None:
            return
        self.status.set("...در حال جستجو…")
        self.parent.update_idletasks()
        try:
            result = repo.find_customers(query)
        except cs.InputError as exc:
            self.status.set(str(exc), "error")
            return
        except Exception as exc:  # noqa: BLE001
            self.status.set(".خواندن اطلاعات از پایگاه داده ناموفق بود", "error")
            messagebox.showerror(t("خطا"), t(".خواندن اطلاعات از پایگاه داده ناموفق بود") + "\n\n" + str(exc))
            return
        if not result.customers:
            self._hide_candidates()
            self._reset_views()
            combined = sum(bool(v) for v in (query.customer_id, query.bill_identifier, query.payment_identifier, query.meter_serial, query.name)) > 1
            self.status.set(NOT_FOUND_COMBINED if combined else NOT_FOUND, "warn")
        elif len(result.customers) == 1:
            self._hide_candidates()
            self._load_customer(result.customers[0], focus=result.focus_bill)
        else:
            self._reset_views()
            self._show_candidates(result)

    def _load_customer(self, info: cs.CustomerInfo, focus: tuple[int, int] | None = None) -> None:
        repo = self._repo
        try:
            bills = repo.list_bills(info.customer_id)
            zone = repo.zone_curve(info.climate_zone)
        except Exception as exc:  # noqa: BLE001
            self.status.set(".خواندن اطلاعات از پایگاه داده ناموفق بود", "error")
            messagebox.showerror(t("خطا"), t(".خواندن اطلاعات از پایگاه داده ناموفق بود") + "\n\n" + str(exc))
            return
        self._info = info
        self._bills = list(reversed(bills))
        self._show_customer(info)
        self._show_bills(repo, bills, focus)
        self.chart.show(figures.customer_figure(bills, info, zone))
        self.fill_estimate_from_customer()
        self.body.to_top()
        self.status.set(f"{info.full_name} — {fmt.number(len(bills))} قبض", "ok")

    # ---- several people with the same name
    def _show_candidates(self, result: cs.LookupResult) -> None:
        self._candidates = list(result.customers)
        rows = [{"name": c.full_name, "bill": fmt.digits(c.bill_identifier), "id": fmt.plain_int(c.customer_id), "category": c.category_name,
                 "place": f"{c.province} / {c.city} / {c.area}", "address": c.address} for c in self._candidates]
        self.candidate_table.set_rows(rows)
        count = fmt.number(len(self._candidates))
        self.candidates_hint.set(f".فقط {count} مورد اول نشان داده شده؛ نام کامل‌تر یا یک شناسه وارد کنید" if result.truncated else f".{count} مشترک با این مشخصات پیدا شد")
        self.candidates_box.pack(fill="x", padx=14, pady=(0, 4), before=self.body)
        self.candidate_table.select_index(0)
        self.status.set(".چند مشترک پیدا شد؛ خودتان را از فهرست بالا انتخاب کنید", "warn")

    def _hide_candidates(self) -> None:
        self.candidates_box.pack_forget()
        self._candidates = []

    def _pick_selected(self) -> None:
        index = self.candidate_table.selected_index()
        if index is None:
            self.status.set(".یکی از ردیف‌های فهرست را انتخاب کنید", "warn")
            return
        self._pick_candidate(index)

    def _pick_candidate(self, index: int) -> None:
        if 0 <= index < len(self._candidates):
            info = self._candidates[index]
            self._hide_candidates()
            self._load_customer(info)

    # ---- housekeeping
    def clear(self) -> None:
        for variable in self.fields.values():
            variable.set("")
        self.province_box.current(0)
        self._hide_candidates()
        self._reset_views()
        self.status.set(READY)
        self.entries["bill"].focus_set()

    def load_sample(self) -> None:
        """Fill the form with a real customer's bill identifier and name, so a visitor can see what to type, and search."""
        repo = self._get_repo()
        if repo is None:
            return
        if not self._samples:
            self._samples = repo.sample_customers(12)
        if not self._samples:
            self.status.set(".در پایگاه داده مشتری‌ای وجود ندارد. ابتدا داده را بارگذاری کنید", "warn")
            return
        sample = self._samples[self._sample_pos % len(self._samples)]
        self._sample_pos += 1
        for variable in self.fields.values():
            variable.set("")
        self.fields["bill"].set(fmt.digits(sample.bill_identifier))
        self.fields["name"].set(sample.full_name)
        self.province_box.current(0)
        self.search()

    def close(self) -> None:
        if self._owns_connection and self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
        self.parent.destroy()

    # ------------------------------------------------------------------------------------------ showing data
    def _reset_views(self) -> None:
        self._info, self._bills = None, []
        self.info_grid.clear()
        self.bill_table.clear()
        self.tier_table.clear()
        for grid in (self.detail_grid, self.payment_grid, self.charge_grid):
            grid.clear()
        self.detail_title.set(".یک قبض را از جدول انتخاب کنید")
        self.badge.set("")
        self.integrity.set("")
        for tile in self.tiles.values():
            tile.set("—")
        self.chart.clear()

    def _show_customer(self, c: cs.CustomerInfo) -> None:
        self.info_grid.set_values([
            c.full_name, fmt.plain_int(c.customer_id), c.category_name, c.tariff_code and fmt.digits(c.tariff_code) or "—", fmt.digits(c.bill_identifier), c.address,
            c.province, c.city, c.area, c.company, fmt.climate_fa(c.climate_zone), fmt.digits(c.phase),
            fmt.digits(c.amperage), f"{fmt.digits(c.contract_power_kw)} کیلووات", fmt.METER_FA.get(c.meter_type, c.meter_type), fmt.digits(c.meter_serial),
            fmt.jalali_date(c.install_date), "—" if c.household_count is None else fmt.digits(c.household_count),
        ])

    def _show_bills(self, repo: cs.CustomerRepository, oldest_first: list[cs.BillRecord], focus: tuple[int, int] | None) -> None:
        summary = repo.summary(oldest_first)
        self.tiles["count"].set(fmt.number(summary.bill_count))
        self.tiles["avg"].set(fmt.kwh(summary.avg_kwh))
        self.tiles["unpaid"].set(fmt.rial(summary.unpaid_amount), fg=COLORS["bad"] if summary.unpaid_amount else COLORS["good"])
        self.tiles["overdue"].set(fmt.rial(summary.overdue_amount), fg=COLORS["bad"] if summary.overdue_amount else COLORS["good"])
        rows, tags = [], []
        for b in self._bills:
            overdue = b.payment_status == "UNPAID" and b.due_date < repo.as_of
            rows.append({
                "period": fmt.month_label(b.jalali_year, b.jalali_month), "kwh": fmt.number(b.consumption_kwh), "total": fmt.number(b.total_amount),
                "payable": fmt.number(b.payable_amount), "due": fmt.jalali_date(b.due_date),
                "status": fmt.status_fa(b.payment_status) + (" — معوق" if overdue else ""),
            })
            tags.append("OVERDUE" if overdue else b.payment_status)
        self.bill_table.set_rows(rows, tags)
        if not rows:
            self.status.set(".برای این مشترک قبضی ثبت نشده است", "warn")
            return
        wanted = next((i for i, b in enumerate(self._bills) if focus is not None and b.key == focus), 0)  # the bill of the payment identifier, else the newest
        self.bill_table.select_index(wanted)

    def _on_bill_selected(self, index: int | None) -> None:
        if index is None or self._info is None or self._repo is None:
            return
        previous = self._bills[index + 1] if index + 1 < len(self._bills) else None  # the list is newest first: the next row is the older bill
        self._show_detail(self._repo.detail(self._bills[index], self._info, previous))

    def _show_detail(self, d: cs.BillDetail) -> None:
        b = d.record
        self.detail_title.set(f"قبض دوره‌ی {fmt.month_label(b.jalali_year, b.jalali_month)}")
        status_text = f"  {fmt.status_fa(b.payment_status)}" + (f" — {fmt.number(d.days_overdue)} روز تأخیر" if d.overdue else "") + "  "
        self.badge.set(status_text, fg=COLORS["bad"] if d.overdue else STATUS_FG[b.payment_status], bg=COLORS["bad_bg"] if d.overdue else STATUS_BG[b.payment_status])

        if d.change_vs_previous_pct is None:
            change_text, change_color = "—", COLORS["text"]
        else:
            sign = "+" if d.change_vs_previous_pct > 0.05 else ""
            change_text = f"{sign}{fmt.percent(d.change_vs_previous_pct)}"
            change_color = COLORS["bad"] if d.change_vs_previous_pct > 0.05 else COLORS["good"] if d.change_vs_previous_pct < -0.05 else COLORS["text"]
        self.detail_grid.set_values([
            f"{fmt.jalali_date(b.period_start)} تا {fmt.jalali_date(b.period_end)} ({fmt.number(b.period_days)} روز)", fmt.READING_FA.get(b.reading_type, b.reading_type),
            fmt.number(b.previous_reading), fmt.number(b.current_reading), fmt.number(b.consumption_kwh), fmt.number(d.daily_kwh, 1), fmt.number(b.normalized_kwh_30), change_text,
        ], colors={7: change_color})

        if b.payment_status == "UNPAID":
            late_text = f"تاکنون {fmt.number(d.days_overdue)} روز از سررسید گذشته" if d.overdue else "هنوز مهلت دارد"
        elif d.paid_days_late:
            late_text = f"قبض {fmt.number(d.paid_days_late)} روز دیرتر از سررسید پرداخت شد"
        else:
            late_text = "در مهلت مقرر"
        self.payment_grid.set_values([
            fmt.status_fa(b.payment_status), fmt.number(b.payable_amount), fmt.jalali_date(b.due_date), fmt.jalali_date(b.payment_date), late_text,
            fmt.digits(self._info.bill_identifier) if self._info else "—", "—" if not b.payment_identifier else fmt.digits(b.payment_identifier),
        ], colors={0: COLORS["bad"] if d.overdue else STATUS_FG[b.payment_status], 4: COLORS["bad"] if d.overdue or d.paid_days_late else COLORS["text"]})

        self.tier_table.set_rows([
            {"tier": fmt.digits(tier.tier_no), "from": fmt.number(tier.from_kwh), "to": "به بالا" if tier.to_kwh is None else fmt.number(tier.to_kwh),
             "rate": fmt.number(tier.rate_rial), "kwh": fmt.number(tier.kwh_30d), "amount": fmt.number(tier.amount_30d)} for tier in d.tiers
        ])
        self.charge_grid.set_values([
            fmt.number(b.consumption_charge), fmt.number(b.subscription_fee), fmt.number(b.fuel_cost), fmt.number(b.vat), fmt.number(b.levy),
            fmt.number(b.insurance), fmt.number(b.total_amount), fmt.number(b.previous_credit), fmt.number(b.rounding_remainder), fmt.number(b.payable_amount),
        ])
        if d.recomputed:
            self.integrity.set(".محاسبه‌ی مجدد از روی دو قرائت کنتور و تعرفه، همه‌ی مبالغ این قبض را تا یک ریال تأیید می‌کند", fg=COLORS["good"])
        else:
            self.integrity.set(".هشدار: محاسبه‌ی مجدد با مبالغ ثبت‌شده در این قبض تفاوت دارد " + "، ".join(d.mismatches), fg=COLORS["bad"])

    # ------------------------------------------------------------------------------------------ estimator
    def fill_estimate_from_customer(self) -> None:
        if self._info is None:
            return
        if self._info.category_code in self._category_codes:
            self.est_category.current(self._category_codes.index(self._info.category_code))
        self.est_vars["power"].set(fmt.digits(self._info.contract_power_kw))
        if self._bills:
            last = self._bills[0]
            self.est_vars["previous"].set(fmt.digits(last.current_reading))
            self.est_vars["current"].set(fmt.digits(last.current_reading + max(0, round(last.consumption_kwh * 30 / max(1, last.period_days)))))
            self.est_vars["credit"].set(fmt.digits(0))

    def estimate(self) -> None:
        tariff = self._tariff()
        if tariff is None:
            self.est_message.set(".تعرفه بارگذاری نشد (config/tariff.json)", fg=COLORS["bad"])
            return
        try:
            result = cs.estimate_bill(tariff, self._category_codes[self.est_category.current()], *(self.est_vars[k].get() for k in ("previous", "current", "days", "power", "credit")))
        except cs.InputError as exc:
            self.est_message.set(str(exc), fg=COLORS["bad"])
            self.est_grid.clear()
            return
        b = result.bill
        self.est_message.set(" ".join([f"نوع مشترک: {result.category_name}.", *result.notes]), fg=COLORS["text"])
        self.est_grid.set_values([
            fmt.number(b.consumption_kwh), fmt.number(b.normalized_kwh_30), fmt.number(b.consumption_charge), fmt.number(b.subscription_fee),
            fmt.number(b.fuel_cost), fmt.number(b.vat), fmt.number(b.levy), fmt.number(b.insurance), fmt.number(b.total_amount),
            fmt.number(b.previous_credit), fmt.number(b.payable_amount), fmt.number(b.rounding_remainder), fmt.number(b.new_credit),
        ], colors={10: COLORS["primary_dark"]})


def open_customer_window(master, theme: Theme, settings, repo: cs.CustomerRepository | None, customer_id: int | None = None,
                         query: cs.LookupQuery | None = None) -> CustomerApp:
    """A customer window as a separate top-level window (used by the admin dashboard to look at one customer)."""
    top = tk.Toplevel(master)
    top.title(t("مشاهده‌ی قبض مشترک"))
    top.geometry(fit_geometry(top, 1180, 780))
    top.configure(bg=COLORS["bg"])
    return CustomerApp(top, theme, settings, repo=repo, initial_id=customer_id, initial_query=query)
