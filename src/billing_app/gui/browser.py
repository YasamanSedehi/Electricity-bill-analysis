"""Phase 9: the admin's data browser - the actual customers, bills and tariffs, not only the analytics about them.

Three pages (customers, bills, tariffs) live inside one tab of the admin window. Customers and bills are READ ONE PAGE AT A
TIME from SQL Server (see app/browse_service.py), so the pages are as quick with 1.2 million bills as with 1,200:

    search box + filters ->  table (click a header to sort, scroll, double-click or Enter to open)  |  detail of the selected row
    pager: first / previous / "page 3 of 96" / next / last, go to page, rows per page, refresh

Search runs while you type (after a short pause) or on Enter. Ctrl+F jumps to the search box, Ctrl+PageDown / Ctrl+PageUp turn the
page, Esc clears. A page reads its data the first time it is shown, not when the dashboard starts.

All data logic is in the service layer (tested without a screen); this file arranges widgets and moves values between them.
"""
from __future__ import annotations

import dataclasses
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from billing_app.app import browse_service as bs
from billing_app.app import customer_service as cs
from billing_app.app import formatting as fmt
from billing_app.domain import jalali
from billing_app.gui.theme import COLORS, STATUS_FG, Theme
from billing_app.gui.widgets import Column, DataTable, InfoGrid, RtlButton, RtlLabel, StatusBar, card, section, t

DEBOUNCE_MS = 400  # a pause in typing this long starts the search
ALL = "همه"
OpenCustomer = Callable[[int, "tuple[int, int] | None"], None]


# ------------------------------------------------------------------------------------------------ pager
class Pager(tk.Frame):
    """«اولین» «قبلی» صفحه ۳ از ۹۶ «بعدی» «آخرین»  |  برو به صفحه [ ] «برو»  |  تعداد در صفحه [۵۰]  |  «تازه‌سازی»

    The first button is at the RIGHT edge (reading order). ``show(page)`` updates the label and enables or disables the buttons.
    """

    def __init__(self, parent, theme: Theme, on_goto: Callable[[int], None], on_size: Callable[[int], None], on_refresh: Callable[[], None],
                 on_error: Callable[[str], None]) -> None:
        super().__init__(parent, bg=COLORS["bg"])
        self.on_goto, self.on_size, self.on_error = on_goto, on_size, on_error
        self.page: bs.Page | None = None
        self.first = RtlButton(self, "اولین", lambda: self._goto(1))
        self.previous = RtlButton(self, "قبلی", lambda: self._step(-1))
        self.label = RtlLabel(self, theme, "", bold=True)
        self.next = RtlButton(self, "بعدی", lambda: self._step(1))
        self.last = RtlButton(self, "آخرین", lambda: self._goto(self.page.pages if self.page else 1))
        self.first.pack(side="right", padx=2)
        self.previous.pack(side="right", padx=2)
        self.label.pack(side="right", padx=14)
        self.next.pack(side="right", padx=2)
        self.last.pack(side="right", padx=2)

        RtlLabel(self, theme, "برو به صفحه:").pack(side="right", padx=(24, 4))
        self.goto_var = tk.StringVar(self)
        self.goto_entry = ttk.Entry(self, textvariable=self.goto_var, justify="center", width=7)
        self.goto_entry.pack(side="right", padx=2)
        self.goto_entry.bind("<Return>", self._goto_typed)
        RtlButton(self, "برو", self._goto_typed).pack(side="right", padx=2)

        RtlLabel(self, theme, "تعداد در صفحه:").pack(side="right", padx=(24, 4))
        self.size_box = ttk.Combobox(self, state="readonly", justify="center", width=6, values=[t(fmt.digits(n)) for n in bs.PAGE_SIZES])
        self.size_box.current(bs.PAGE_SIZES.index(bs.DEFAULT_PAGE_SIZE))
        self.size_box.pack(side="right", padx=2)
        self.size_box.bind("<<ComboboxSelected>>", lambda _e: self.on_size(bs.PAGE_SIZES[self.size_box.current()]))

        RtlButton(self, "تازه‌سازی", on_refresh).pack(side="left", padx=2)
        self.show(None)

    def show(self, page: bs.Page | None) -> None:
        self.page = page
        if page is None:
            self.label.set("—")
            for button in (self.first, self.previous, self.next, self.last):
                button.state(["disabled"])
            return
        self.label.set(f"صفحه {fmt.number(page.page)} از {fmt.number(page.pages)}")
        at_start, at_end = page.page <= 1, page.page >= page.pages
        for button, disabled in ((self.first, at_start), (self.previous, at_start), (self.next, at_end), (self.last, at_end)):
            button.state(["disabled"] if disabled else ["!disabled"])
        self.size_box.current(bs.PAGE_SIZES.index(page.page_size))
        self.goto_var.set("")

    def _goto(self, number: int) -> None:
        if self.page is not None:
            self.on_goto(min(max(1, number), self.page.pages))

    def _step(self, delta: int) -> None:
        if self.page is not None and 1 <= self.page.page + delta <= self.page.pages:
            self.on_goto(self.page.page + delta)

    def step(self, delta: int) -> None:
        """For the keyboard shortcuts: one page forward (+1) or back (-1); does nothing at the ends."""
        self._step(delta)

    def _goto_typed(self, _event=None) -> None:
        if self.page is None:
            return
        try:
            number = cs.parse_positive_int(self.goto_var.get(), "شماره‌ی صفحه", 1)
        except cs.InputError as exc:
            self.on_error(str(exc))
            return
        self._goto(number)


# ------------------------------------------------------------------------------------------------ pages that read on first view
class LazyPage(ttk.Frame):
    """A page that reads its data the first time it is shown (not at start-up) and again on "reload"."""

    def __init__(self, parent, theme: Theme, status: StatusBar) -> None:
        super().__init__(parent, padding=10)
        self.theme, self.status = theme, status
        self.repo: bs.BrowseRepository | None = None
        self.customer_repo: cs.CustomerRepository | None = None
        self._loaded = False
        self.bind("<Map>", lambda _e: self.ensure_loaded())  # Tk sends <Map> when the page's tab is selected

    def attach(self, repo: bs.BrowseRepository | None, customer_repo: cs.CustomerRepository | None = None) -> None:
        """Give the page its database access (the admin window does this once it is connected)."""
        changed = repo is not self.repo
        self.repo, self.customer_repo = repo, customer_repo
        if changed:
            self._loaded = False
            if repo is not None and self.winfo_ismapped():
                self.ensure_loaded()

    def ensure_loaded(self) -> None:
        if self._loaded:
            return
        if self.repo is None:
            self.status.set(".اتصال به پایگاه داده برقرار نیست؛ پس از رفع مشکل «بارگذاری مجدد» را بزنید", "warn")
            return
        self._loaded = True  # set first: a failed read must not repeat (and repeat the error) on every tab switch
        self._first_load()

    def reload_if_loaded(self) -> None:
        if self._loaded:
            self._reload()

    def _first_load(self) -> None:
        raise NotImplementedError

    def _reload(self) -> None:
        raise NotImplementedError


class BrowserPage(LazyPage):
    """Search + filters, a paged table, a detail panel and a pager. Subclasses say which columns, filters and details."""

    noun = ""  # "مشترکان": heads the row count above the table
    hint = ""  # what the search box searches
    detail_title = ""
    open_label = ""
    export_name = "export.csv"
    columns: list[Column] = []
    sort_keys: tuple[str, ...] = ()
    detail_labels: list[str] = []

    def __init__(self, parent, theme: Theme, status: StatusBar, open_customer: OpenCustomer) -> None:
        super().__init__(parent, theme, status)
        self._open_customer = open_customer
        self.page: bs.Page | None = None
        self.lookups = bs.Lookups()
        self.request = bs.PageRequest()
        self._filters: dict[str, tuple[ttk.Combobox, list[str]]] = {}
        self._timer = None
        self._last_text = ""
        self._last_filter = None
        self._last_total: int | None = None
        self._build()

    # ------------------------------------------------------------------------------------------ construction
    def _build(self) -> None:
        theme = self.theme
        toolbar = card(self, padding=10)
        toolbar.pack(fill="x")
        row = tk.Frame(toolbar, bg=COLORS["card"])
        row.pack(fill="x")
        RtlLabel(row, theme, "جستجو:", bold=True, bg=COLORS["card"]).pack(side="right", padx=(0, 6))
        self.search_var = tk.StringVar(self)
        self.search_entry = ttk.Entry(row, textvariable=self.search_var, justify="right", width=38, font=theme.font(11))
        self.search_entry.pack(side="right", padx=4)
        RtlButton(row, "جستجو", self.apply_search, accent=True).pack(side="right", padx=4)
        RtlButton(row, "پاک کردن", self.clear_search).pack(side="right", padx=4)
        self.export_button = RtlButton(row, "ذخیره به صورت CSV", self.export)
        self.export_button.pack(side="left", padx=4)
        RtlLabel(toolbar, theme, self.hint, size=theme.size - 1, fg=COLORS["muted"], bg=COLORS["card"]).pack(fill="x", pady=(4, 0))
        filters = tk.Frame(toolbar, bg=COLORS["card"])
        filters.pack(fill="x", pady=(6, 0))
        self._build_filters(filters)

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, pady=8)
        body.columnconfigure(0, weight=0)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        detail = section(body, theme, self.detail_title)
        detail.grid(row=0, column=0, sticky="ns", padx=(8, 0))  # the secondary panel is on the left in a right-to-left layout
        self.detail_grid = InfoGrid(detail, theme, self.detail_labels, value_wrap=210)
        self.detail_grid.pack(fill="x")
        self.open_button = RtlButton(detail, self.open_label, self.open_selected, accent=True)
        self.open_button.pack(fill="x", pady=(12, 0))
        self.open_button.state(["disabled"])

        box = card(body)
        box.grid(row=0, column=1, sticky="nsew")
        self.count_label = RtlLabel(box, theme, "", bold=True, fg=COLORS["primary_dark"], bg=COLORS["card"])
        self.count_label.pack(fill="x", pady=(0, 6))
        self.table = DataTable(box, theme, self.columns, height=14, on_select=self._selected, on_open=self._opened, on_sort=self._sorted, sort_keys=self.sort_keys)
        self.table.pack(fill="both", expand=True)
        self._style_table()

        self.pager = Pager(self, theme, self.goto_page, self.set_page_size, self.refresh, lambda message: self.status.set(message, "error"))
        self.pager.pack(fill="x")

        tree = self.table.tree
        for sequence in ("<Control-f>", "<Control-F>"):
            tree.bind(sequence, self._focus_search)
            self.search_entry.bind(sequence, self._focus_search)
        tree.bind("<Control-Next>", lambda _e: self._key_page(1))
        tree.bind("<Control-Prior>", lambda _e: self._key_page(-1))
        self.search_entry.bind("<Return>", lambda _e: self.apply_search())
        self.search_entry.bind("<KeyRelease>", self._typed)
        self.search_entry.bind("<Escape>", lambda _e: self.clear_search())

    def _build_filters(self, bar) -> None:  # pragma: no cover - overridden
        pass

    def _style_table(self) -> None:
        pass

    def _add_filter(self, bar, key: str, label: str, items: list[tuple[str, str]], width: int = 16) -> None:
        """A drop-down: "همه" plus ``items`` (value, Persian name). ``choice(key)`` gives the chosen value or None."""
        RtlLabel(bar, self.theme, label + ":", bg=COLORS["card"]).pack(side="right", padx=(14, 4))
        combo = ttk.Combobox(bar, state="readonly", justify="right", width=width, values=[t(ALL)] + [t(name) for _v, name in items])
        combo.current(0)
        combo.pack(side="right")
        combo.bind("<<ComboboxSelected>>", lambda _e: self.apply_search())
        self._filters[key] = (combo, [value for value, _n in items])

    def _set_filter_items(self, key: str, items: list[tuple[str, str]]) -> None:
        combo, _values = self._filters[key]
        combo.configure(values=[t(ALL)] + [t(name) for _v, name in items])
        combo.current(0)
        self._filters[key] = (combo, [value for value, _n in items])

    def choice(self, key: str):
        combo, values = self._filters[key]
        index = combo.current()
        return values[index - 1] if 1 <= index <= len(values) else None

    def select_choice(self, key: str, value) -> None:
        """Pick ``value`` in a filter drop-down (as the user would) and search again."""
        combo, values = self._filters[key]
        combo.current(0 if value is None else values.index(value) + 1)
        self.apply_search()

    # ------------------------------------------------------------------------------------------ subclass hooks
    def current_filter(self):
        raise NotImplementedError

    def fetch(self, flt, request: bs.PageRequest, known_total: int | None) -> bs.Page:
        raise NotImplementedError

    def show_row(self, row: dict) -> dict:
        raise NotImplementedError

    def row_tag(self, row: dict) -> str:
        return ""

    def fill_detail(self, row: dict) -> None:
        raise NotImplementedError

    def open_row(self, row: dict) -> None:
        raise NotImplementedError

    def run_export(self, path: Path, flt, request: bs.PageRequest) -> bs.ExportResult:
        raise NotImplementedError

    def lookup_items(self) -> dict[str, list[tuple[str, str]]]:
        return {}

    # ------------------------------------------------------------------------------------------ loading
    def _first_load(self) -> None:
        try:
            self.lookups = self.repo.lookups()
            for key, items in self.lookup_items().items():
                self._set_filter_items(key, items)
        except Exception as exc:  # noqa: BLE001 - the page still works without its drop-down values
            self.status.set(f":خواندن فهرست فیلترها ناموفق بود {type(exc).__name__}", "warn")
        self.load(1)

    def _reload(self) -> None:
        self.refresh()

    def load(self, page: int | None = None, recount: bool = False) -> None:
        """Read one page for the current search, filters and sort. The total is reused while the filter is unchanged."""
        if self.repo is None:
            self.status.set(".اتصال به پایگاه داده برقرار نیست", "warn")
            return
        flt = self.current_filter()
        known = None if recount or flt != self._last_filter else self._last_total
        request = dataclasses.replace(self.request, page=page or self.request.page)
        self.status.set("...در حال خواندن", "info")
        self.update_idletasks()
        try:
            result = self.fetch(flt, request, known)
        except Exception as exc:  # noqa: BLE001 - show the real reason; the old page stays on screen
            self.status.set(f":خواندن اطلاعات ناموفق بود {type(exc).__name__}: {str(exc).splitlines()[0][:160] if str(exc) else ''}", "error")
            return
        self.page, self.request = result, dataclasses.replace(request, page=result.page)
        self._last_filter, self._last_total = flt, result.total
        self._show(result)

    def _show(self, result: bs.Page) -> None:
        rows = [self.show_row(row) for row in result.rows]
        self.table.set_rows(rows, [self.row_tag(row) for row in result.rows])
        self.table.set_sort(*result.sort)
        self.pager.show(result)
        self.count_label.set(f"{self.noun} — {bs.describe_page(result)}")
        self._selected(None)
        if result.total == 0:
            self.status.set(".موردی با این جستجو و فیلترها پیدا نشد", "warn")
        else:
            self.status.set(f"{self.noun}: صفحه‌ی {fmt.number(result.page)} از {fmt.number(result.pages)} خوانده شد.", "ok")

    # ------------------------------------------------------------------------------------------ the user's actions
    def apply_search(self) -> None:
        """Search + filters changed: back to page 1."""
        self._cancel_timer()
        self._last_text = self.search_var.get()
        self.load(1)

    def clear_search(self) -> None:
        self._cancel_timer()
        self.search_var.set("")
        for combo, _values in self._filters.values():
            combo.current(0)
        self.search_entry.focus_set()
        self.apply_search()

    def _typed(self, _event=None) -> None:
        if self.search_var.get() == self._last_text:  # Enter, arrows, Shift ...: nothing changed
            return
        self._cancel_timer()
        self._timer = self.after(DEBOUNCE_MS, self.apply_search)

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None

    def goto_page(self, number: int) -> None:
        self.load(number)

    def set_page_size(self, size: int) -> None:
        self.request = dataclasses.replace(self.request, page_size=size)
        self.load(1)

    def refresh(self) -> None:
        if not self._loaded:  # never shown yet: the first load also fills the drop-downs
            self.ensure_loaded()
            return
        self.load(recount=True)

    def _sorted(self, key: str, descending: bool) -> None:
        self.request = dataclasses.replace(self.request, sort_key=key, descending=descending)
        self.load(1)

    def _key_page(self, delta: int):
        self.pager.step(delta)
        return "break"

    def _focus_search(self, _event=None):
        self.search_entry.focus_set()
        return "break"

    def _selected(self, index: int | None) -> None:
        if index is None or self.page is None or not 0 <= index < len(self.page.rows):
            self.detail_grid.clear()
            self.open_button.state(["disabled"])
            return
        self.open_button.state(["!disabled"])
        self.fill_detail(self.page.rows[index])

    def _opened(self, index: int) -> None:
        if self.page is not None and 0 <= index < len(self.page.rows):
            self.open_row(self.page.rows[index])

    def open_selected(self) -> None:
        index = self.table.selected_index()
        if index is not None:
            self._opened(index)

    def export(self) -> None:
        if self.repo is None:
            return
        path = filedialog.asksaveasfilename(title=t("ذخیره‌ی نتیجه‌ی جستجو"), defaultextension=".csv", initialfile=self.export_name,
                                            filetypes=[(t("فایل CSV"), "*.csv")])
        if not path:
            return
        self.status.set("...در حال نوشتن فایل", "info")
        self.update_idletasks()
        try:
            result = self.run_export(Path(path), self.current_filter(), self.request)
        except Exception as exc:  # noqa: BLE001 - a read-only folder, a file open in Excel, a lost connection
            self.status.set(".ذخیره‌ی فایل ناموفق بود", "error")
            messagebox.showerror(t("خطا در ذخیره"), t(".ذخیره‌ی فایل ناموفق بود") + "\n\n" + str(exc))
            return
        if result.truncated:
            self.status.set(f".فقط {fmt.number(result.rows)} ردیف اول ذخیره شد (سقف فایل). برای ذخیره‌ی همه، جستجو را محدودتر کنید", "warn")
        else:
            self.status.set(f".{fmt.number(result.rows)} ردیف در فایل ذخیره شد", "ok")


# ------------------------------------------------------------------------------------------------ customers
class CustomersPage(BrowserPage):
    noun = "مشترکان"
    hint = ".جستجو در نام، شناسه‌ی مشتری (یا ابتدای آن)، آدرس، شناسه‌ی قبض و شماره‌ی کنتور. با چند کلمه، همه‌ی کلمه‌ها باید در مشترک باشند"
    detail_title = "مشخصات مشترک انتخاب‌شده"
    open_label = "مشاهده‌ی قبض‌های این مشترک"
    export_name = "customers.csv"
    columns = [
        Column("customer_id", "شناسه‌ی مشتری", 110), Column("name", "نام", 150, stretch=True), Column("category", "نوع", 75), Column("province", "استان", 90),
        Column("area", "منطقه", 100), Column("bill_identifier", "شناسه‌ی قبض", 115), Column("power", "قدرت (کیلووات)", 90), Column("meter", "کنتور", 70),
        Column("install", "تاریخ نصب", 85),
    ]
    sort_keys = ("customer_id", "name", "category", "province", "area", "bill_identifier", "power", "meter", "install")
    _BASE = ["نام", "شناسه‌ی مشتری", "نوع مشترک", "استان", "شهر", "منطقه", "آدرس", "اقلیم", "شناسه‌ی قبض", "فاز / آمپر", "قدرت قراردادی", "نوع کنتور",
             "شماره‌ی کنتور", "تاریخ نصب", "تعداد خانوار"]
    _SUMMARY = ["تعداد قبض", "میانگین مصرف", "مبلغ پرداخت‌نشده", "مبلغ معوق"]
    detail_labels = _BASE + _SUMMARY

    def _build_filters(self, bar) -> None:
        self._add_filter(bar, "province", "استان", [])
        self._add_filter(bar, "category", "نوع مشترک", [])

    def lookup_items(self) -> dict[str, list[tuple[str, str]]]:
        return {"province": [(p, p) for p in self.lookups.provinces], "category": list(self.lookups.categories)}

    def current_filter(self) -> bs.CustomerFilter:
        return bs.CustomerFilter(self.search_var.get(), self.choice("province"), self.choice("category"))

    def fetch(self, flt, request, known_total) -> bs.Page:
        return self.repo.customers(flt, request, known_total)

    def show_row(self, r: dict) -> dict:
        return {"customer_id": fmt.plain_int(r["customer_id"]), "name": r["full_name_fa"], "category": r["category_name"], "province": r["province_fa"],
                "area": r["area_fa"], "bill_identifier": fmt.digits(r["bill_identifier"]), "power": fmt.digits(r["contract_power_kw"]),
                "meter": fmt.METER_FA.get(r["meter_type"], r["meter_type"]), "install": fmt.jalali_date(r["install_date"])}

    def fill_detail(self, r: dict) -> None:
        values = [r["full_name_fa"], fmt.plain_int(r["customer_id"]), r["category_name"], r["province_fa"], r["city_fa"], r["area_fa"], r["address_fa"],
                  fmt.climate_fa(r["climate_zone"]), fmt.digits(r["bill_identifier"]), f"{fmt.digits(r['phase'])} / {fmt.digits(r['amperage'])}",
                  f"{fmt.digits(r['contract_power_kw'])} کیلووات", fmt.METER_FA.get(r["meter_type"], r["meter_type"]), r["meter_serial"],
                  fmt.jalali_date(r["install_date"]), "—" if r["household_count"] is None else fmt.digits(r["household_count"])]
        summary, colors = ["—"] * len(self._SUMMARY), {}
        if self.customer_repo is not None:  # one indexed range read: this customer's bills only
            try:
                s = self.customer_repo.summary(self.customer_repo.list_bills(r["customer_id"]))
                summary = [fmt.number(s.bill_count), fmt.kwh(s.avg_kwh), fmt.rial(s.unpaid_amount), fmt.rial(s.overdue_amount)]
                base = len(values)
                colors = {base + 2: COLORS["bad"] if s.unpaid_amount else COLORS["good"], base + 3: COLORS["bad"] if s.overdue_amount else COLORS["good"]}
            except Exception:  # noqa: BLE001 - the details above are still right; the summary just stays empty
                pass
        self.detail_grid.set_values(values + summary, colors)

    def open_row(self, r: dict) -> None:
        self._open_customer(r["customer_id"], None)

    def run_export(self, path, flt, request) -> bs.ExportResult:
        return self.repo.export_customers(path, flt, request)


# ------------------------------------------------------------------------------------------------ bills
class BillsPage(BrowserPage):
    noun = "قبض‌ها"
    hint = ".جستجو در شناسه‌ی مشتری (یا ابتدای آن)، نام مشترک، شناسه‌ی پرداخت و شناسه‌ی قبض"
    detail_title = "مشخصات قبض انتخاب‌شده"
    open_label = "مشاهده‌ی جزئیات کامل قبض"
    export_name = "bills.csv"
    columns = [
        Column("period", "دوره", 95), Column("customer_id", "شناسه‌ی مشتری", 110), Column("name", "نام مشترک", 140, stretch=True),
        Column("kwh", f"مصرف ({fmt.UNIT_KWH})", 105), Column("payable", "قابل پرداخت (ریال)", 125), Column("due", "سررسید", 85), Column("paid", "تاریخ پرداخت", 95),
        Column("status", "وضعیت", 130),
    ]
    sort_keys = ("period", "customer_id", "kwh", "payable", "due", "paid", "status")
    detail_labels = ["مشترک", "شناسه‌ی مشتری", "استان", "نوع مشترک", "دوره‌ی مصرف", "بازه‌ی قرائت", "نوع قرائت", "قرائت قبلی", "قرائت فعلی",
                     f"مصرف ({fmt.UNIT_KWH})", "جمع دوره (ریال)", "بستانکاری قبلی (ریال)", "قابل پرداخت (ریال)", "وضعیت", "سررسید", "تاریخ پرداخت", "شناسه‌ی پرداخت"]
    STATUS_ITEMS = [(bs.OVERDUE, "معوق (سررسید گذشته)")] + [(code, fmt.status_fa(code)) for code in ("UNPAID", "PAID_ON_TIME", "PAID_LATE", "SETTLED")]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.request = dataclasses.replace(self.request, sort_key=bs.BILL_DEFAULT_SORT[0], descending=bs.BILL_DEFAULT_SORT[1])

    def _build_filters(self, bar) -> None:
        self._add_filter(bar, "status", "وضعیت", self.STATUS_ITEMS, width=20)
        self._add_filter(bar, "year", "سال", [], width=8)
        self._add_filter(bar, "month", "ماه", [(str(n), name) for n, name in enumerate(jalali.MONTH_NAMES_FA, start=1)], width=10)
        self._add_filter(bar, "province", "استان", [])
        self._add_filter(bar, "category", "نوع مشترک", [], width=12)

    def _style_table(self) -> None:
        for code in STATUS_FG:
            self.table.tag_style(code, fg=STATUS_FG[code])
        self.table.tag_style("OVERDUE", fg=COLORS["bad"], bg=COLORS["bad_bg"])

    def lookup_items(self) -> dict[str, list[tuple[str, str]]]:
        return {"year": [(str(y), fmt.digits(y)) for y in self.lookups.years], "province": [(p, p) for p in self.lookups.provinces],
                "category": list(self.lookups.categories)}

    def current_filter(self) -> bs.BillFilter:
        year, month = self.choice("year"), self.choice("month")
        return bs.BillFilter(self.search_var.get(), self.choice("status"), int(year) if year else None, int(month) if month else None,
                             self.choice("province"), self.choice("category"))

    def fetch(self, flt, request, known_total) -> bs.Page:
        return self.repo.bills(flt, request, known_total)

    @staticmethod
    def _status_text(r: dict) -> str:
        return fmt.status_fa(r["payment_status"]) + (" — معوق" if r["overdue"] else "")

    def show_row(self, r: dict) -> dict:
        return {"period": fmt.month_label(r["jalali_year"], r["jalali_month"]), "customer_id": fmt.plain_int(r["customer_id"]), "name": r["customer_name"],
                "kwh": fmt.number(r["consumption_kwh"]), "payable": fmt.number(r["payable_amount"]), "due": fmt.jalali_date(r["due_date"]),
                "paid": fmt.jalali_date(r["payment_date"]), "status": self._status_text(r)}

    def row_tag(self, r: dict) -> str:
        return "OVERDUE" if r["overdue"] else r["payment_status"]

    def fill_detail(self, r: dict) -> None:
        values = [r["customer_name"], fmt.plain_int(r["customer_id"]), r["province_fa"], r["category_name"], fmt.month_label(r["jalali_year"], r["jalali_month"]),
                  f"{fmt.jalali_date(r['period_start'])} تا {fmt.jalali_date(r['period_end'])} ({fmt.number(r['period_days'])} روز)",
                  fmt.READING_FA.get(r["reading_type"], r["reading_type"]), fmt.number(r["previous_reading"]), fmt.number(r["current_reading"]),
                  fmt.number(r["consumption_kwh"]), fmt.number(r["total_amount"]), fmt.number(r["previous_credit"]), fmt.number(r["payable_amount"]),
                  self._status_text(r), fmt.jalali_date(r["due_date"]), fmt.jalali_date(r["payment_date"]),
                  "—" if not r["payment_identifier"] else fmt.digits(r["payment_identifier"])]
        color = COLORS["bad"] if r["overdue"] else STATUS_FG.get(r["payment_status"], COLORS["text"])
        self.detail_grid.set_values(values, {12: COLORS["primary_dark"], 13: color})

    def open_row(self, r: dict) -> None:
        self._open_customer(r["customer_id"], (r["jalali_year"], r["jalali_month"]))

    def run_export(self, path, flt, request) -> bs.ExportResult:
        return self.repo.export_bills(path, flt, request)


# ------------------------------------------------------------------------------------------------ tariffs
class TariffPage(LazyPage):
    """The price blocks of every customer category. Small, so it is read whole and searched/sorted in the table itself."""

    def __init__(self, parent, theme: Theme, status: StatusBar) -> None:
        super().__init__(parent, theme, status)
        RtlLabel(self, theme, ".پله‌های قیمت هر نوع مشترک (بر مبنای مصرف ۳۰ روزه). ستون «منبع» می‌گوید نرخ از قبض نمونه آمده، کالیبره شده یا ساختگی است",
                 fg=COLORS["muted"], wraplength=1000).pack(fill="x", pady=(0, 6))
        box = section(self, theme, "پله‌های تعرفه")
        box.pack(fill="both", expand=True)
        self.table = DataTable(box, theme, [
            Column("category", "نوع مشترک", 140), Column("code", "کد تعرفه", 90), Column("tier", "پله", 60), Column("from", f"از ({fmt.UNIT_KWH})", 120),
            Column("to", f"تا ({fmt.UNIT_KWH})", 120), Column("rate", "نرخ (ریال)", 110), Column("source", "منبع نرخ", 140, stretch=True)], height=16, searchable=True)
        self.table.pack(fill="both", expand=True)

    def _first_load(self) -> None:
        self._reload()

    def _reload(self) -> None:
        try:
            rows = self.repo.tariff_rows()
        except Exception as exc:  # noqa: BLE001
            self.status.set(f":خواندن تعرفه‌ها ناموفق بود {type(exc).__name__}", "error")
            return
        display = [{"category": r["category_name"], "code": "—" if not r["tariff_code"] else fmt.digits(r["tariff_code"]), "tier": fmt.digits(r["tier_no"]),
                    "from": fmt.number(r["from_kwh"]), "to": "به بالا" if r["to_kwh"] is None else fmt.number(r["to_kwh"]), "rate": fmt.number(r["rate_rial"]),
                    "source": fmt.TARIFF_SOURCE_FA.get(r["source"], r["source"])} for r in rows]
        sortable = [{"category": r["category_code"], "code": r["tariff_code"] or "", "tier": r["tier_no"], "from": r["from_kwh"],
                     "to": 10 ** 9 if r["to_kwh"] is None else r["to_kwh"], "rate": r["rate_rial"], "source": r["source"]} for r in rows]
        self.table.set_rows(display, None, sortable)
        self.status.set(f".{fmt.number(len(rows))} پله‌ی تعرفه خوانده شد", "ok")
