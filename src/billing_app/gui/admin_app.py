"""Phase 7: the admin dashboard.

It reads the small ``analytics_*`` tables written by Phase 4 (never ``dbo.bills`` itself, so it opens instantly even with
millions of bills) and shows them as KPI tiles, charts and sortable tables. Two buttons start long jobs as SEPARATE
processes with live output: "refresh analytics" (scripts/run_analytics.py) and "run benchmark" (scripts/run_benchmark.py).
Double-clicking a customer anywhere opens that customer's bills in the Phase 6 window.

Data logic is in app/admin_service.py, the figures are in gui/figures.py, both tested without a display.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

from billing_app.app import admin_service as admin
from billing_app.app import customer_service as cs
from billing_app.app import formatting as fmt
from billing_app.app.process import ProcessRunner, script_command
from billing_app.gui import figures
from billing_app.gui.theme import COLORS, Theme
from billing_app.gui.widgets import (ChartFrame, Column, DataTable, KpiCard, LogBox, RtlButton, RtlLabel, ScrollFrame, StatusBar, add_tabs_rtl, section, t)

POLL_MS = 150


# ------------------------------------------------------------------------------------------------ table helpers
def num(key: str, decimals: int = 0):
    return (lambda r: fmt.number(r[key], decimals)), (lambda r: r[key])


def txt(key: str, mapper: Callable[[str], str] | None = None):
    return (lambda r: mapper(r[key]) if mapper else str(r[key])), (lambda r: r[key])


def cust(key: str = "customer_id"):
    return (lambda r: fmt.plain_int(r[key])), (lambda r: r[key])


def build_rows(rows: list[dict], mapping: dict) -> tuple[list[dict], list[dict]]:
    """(display strings, sort values) for a DataTable. ``mapping``: column key -> (display function, sort function)."""
    display = [{key: show(row) for key, (show, _) in mapping.items()} for row in rows]
    sortable = [{key: sort(row) for key, (_, sort) in mapping.items()} for row in rows]
    return display, sortable


# ------------------------------------------------------------------------------------------------ background job panel
class JobPanel(tk.Frame):
    """Start / stop a script as a separate process, show its output, call ``on_done(success)`` when it ends."""

    def __init__(self, parent, theme: Theme, root, title: str, options: dict[str, list[str]], script: str, on_done: Callable[[bool], None],
                 status: StatusBar, height: int = 9) -> None:
        super().__init__(parent, bg=COLORS["bg"])
        self.root, self.script, self.on_done, self.status, self.options = root, script, on_done, status, options
        self.runner: ProcessRunner | None = None
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 6))
        self.start_button = RtlButton(bar, title, self.start, accent=True)
        self.start_button.pack(side="right")
        self.stop_button = RtlButton(bar, "توقف", self.stop)
        self.stop_button.pack(side="right", padx=6)
        self.stop_button.state(["disabled"])
        self.choice = ttk.Combobox(bar, values=[t(k) for k in options], state="readonly", justify="right", width=26)
        self.choice.current(0)
        self.choice.pack(side="right", padx=6)
        self.log = LogBox(self, theme, height=height)
        self.log.pack(fill="both", expand=True)

    def start(self) -> None:
        if self.runner is not None and self.runner.running:
            return
        label = list(self.options)[self.choice.current()]
        self.log.clear()
        self.runner = ProcessRunner(script_command(self.script, *self.options[label]))
        try:
            self.runner.start()
        except OSError as exc:
            self.status.set(f"اجرای برنامه ممکن نشد: {exc}", "error")
            return
        self.log.append([f"> {' '.join(self.runner.command[2:])}"])
        self.start_button.state(["disabled"])
        self.stop_button.state(["!disabled"])
        self.status.set("در حال اجرا… (پنجره قفل نمی‌شود؛ می‌توانید خروجی را دنبال کنید)", "info")
        self.root.after(POLL_MS, self._poll)

    def stop(self) -> None:
        if self.runner is not None:
            self.runner.stop()

    def _poll(self) -> None:
        runner = self.runner
        if runner is None:
            return
        self.log.append(runner.drain())
        if not runner.finished:
            self.root.after(POLL_MS, self._poll)
            return
        ok = runner.returncode == 0
        self.start_button.state(["!disabled"])
        self.stop_button.state(["disabled"])
        if runner.stopped_by_user:
            self.status.set(".اجرا توسط شما متوقف شد", "warn")
        elif ok:
            self.status.set(".اجرا با موفقیت تمام شد", "ok")
        else:
            self.status.set(f"اجرا با خطا تمام شد (کد {fmt.digits(runner.returncode)}). خروجی بالا را بررسی کنید.", "error")
        self.on_done(ok and not runner.stopped_by_user)

    @property
    def running(self) -> bool:
        return self.runner is not None and self.runner.running


# ------------------------------------------------------------------------------------------------ the dashboard
class AdminApp:
    def __init__(self, root, theme: Theme, settings, repo: admin.AdminRepository | None = None, customer_repo: cs.CustomerRepository | None = None) -> None:
        self.root, self.theme, self.settings = root, theme, settings
        self._admin_repo, self._customer_repo = repo, customer_repo
        self._conn = None
        self.data = admin.AdminData()
        self.benchmark_path = settings.path("paths.data_dir") / "benchmark" / "results.json"
        self._updaters: list[Callable[[], None]] = []
        self._build()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(50, self.reload)

    # ------------------------------------------------------------------------------------------ skeleton
    def _build(self) -> None:
        theme = self.theme
        header = tk.Frame(self.root, bg=COLORS["header"], padx=18, pady=12)
        header.pack(fill="x")
        RtlButton(header, "بارگذاری مجدد", self.reload).pack(side="left")
        search = tk.Frame(header, bg=COLORS["header"])
        search.pack(side="left", padx=(0, 14))
        RtlLabel(search, theme, ":جستجوی مشترک (نام، شناسه‌ی قبض/پرداخت/مشتری یا شماره‌ی کنتور)", size=theme.size - 1, fg="#c9d6e6", bg=COLORS["header"]).pack(anchor="e")
        row = tk.Frame(search, bg=COLORS["header"])
        row.pack(anchor="e", pady=(2, 0))
        self.quick_var = tk.StringVar()
        self.quick_entry = ttk.Entry(row, textvariable=self.quick_var, width=34, justify="right")
        self.quick_entry.pack(side="right", padx=(6, 0))
        self.quick_entry.bind("<Return>", lambda _e: self.quick_search())
        RtlButton(row, "جستجو", self.quick_search).pack(side="right")
        RtlLabel(header, theme, "داشبورد مدیریت مصرف برق", size=theme.size + 6, bold=True, fg=COLORS["header_text"], bg=COLORS["header"]).pack(fill="x")
        self.run_label = RtlLabel(header, theme, "", fg="#c9d6e6", bg=COLORS["header"])
        self.run_label.pack(fill="x")

        self.status = StatusBar(self.root, theme)
        self.status.pack(side="bottom", fill="x")
        self.banner = RtlLabel(self.root, theme, "", fg=COLORS["warn"], bg=COLORS["warn_bg"], wraplength=1000, padx=12, pady=6)

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=12, pady=8)
        pages = [("نمای کلی", self._page_overview()), ("روند مصرف", self._page_trends()), ("استان‌ها", self._page_provinces()),
                 ("اقلیم و مناطق", self._page_regions()), ("توزیع و دسته‌بندی", self._page_distribution()), ("پرمصرف‌ها", self._page_top_customers()),
                 ("مطالبات", self._page_receivables()), ("مصرف غیرعادی", self._page_anomalies())]
        add_tabs_rtl(self.notebook, pages)

    def _page(self) -> ScrollFrame:
        """A page that scrolls when it is taller than the window. Build the content in ``.inner`` and return the page itself."""
        scroll = ScrollFrame(self.notebook)
        scroll.inner.configure(padx=10, pady=10)
        return scroll

    def _chart_and_table(self, parent, table_title: str, columns: list[Column], height: int = 12, on_open=None, chart_size: tuple[int, int] = (560, 520)):
        """Chart on the left, table on the right. Returns (ChartFrame, DataTable). The chart asks for a fixed size so the page height is predictable."""
        parent.columnconfigure(0, weight=3)
        parent.columnconfigure(1, weight=4)
        chart = ChartFrame(parent, width=chart_size[0], height=chart_size[1])
        chart.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        box = section(parent, self.theme, table_title)
        box.grid(row=0, column=1, sticky="nsew")
        table = DataTable(box, self.theme, columns, height=height, on_open=on_open)
        table.pack(fill="both", expand=True)
        return chart, table

    # ------------------------------------------------------------------------------------------ pages
    def _page_overview(self) -> ScrollFrame:
        scroll = self._page()
        page = scroll.inner
        self.tiles_frame = ttk.Frame(page)
        self.tiles_frame.pack(fill="x")
        self.tiles: dict[str, KpiCard] = {}
        self.tile_order = list(fmt.KPI_FA)
        for index, key in enumerate(self.tile_order):
            card = KpiCard(self.tiles_frame, self.theme, fmt.KPI_FA[key][0])
            card.grid(row=index // 4, column=3 - index % 4, sticky="nsew", padx=5, pady=5)  # first tile at the right edge
            self.tiles[key] = card
        for column in range(4):
            self.tiles_frame.columnconfigure(column, weight=1, uniform="kpi")
        box = section(page, self.theme, "به‌روزرسانی تحلیل‌ها (اجرای Spark در یک فرایند جدا)")
        box.pack(fill="both", expand=True, pady=(10, 0))
        self.analytics_job = JobPanel(box, self.theme, self.root, "به‌روزرسانی تحلیل‌ها", {"Spark (پیشنهادی)": ["--engine", "spark"], "pandas (آهسته‌تر)": ["--engine", "pandas"]},
                                      "run_analytics.py", self._analytics_done, self.status)
        self.analytics_job.pack(fill="both", expand=True)
        self._updaters.append(self._update_overview)
        return scroll

    def _page_trends(self) -> ScrollFrame:
        scroll = self._page()
        page = scroll.inner
        chart, table = self._chart_and_table(page, "مصرف سالانه", [
            Column("year", "سال", 70), Column("months", "ماه‌ها", 60), Column("bills", "قبض‌ها", 90), Column("kwh", f"کل مصرف ({fmt.UNIT_KWH})", 130),
            Column("avg", "میانگین هر قبض", 110), Column("avg_month", "میانگین ماهانه", 120), Column("billed", "جمع صادره (ریال)", 150, stretch=True)], height=6)
        self._mapping_yearly = {"year": (lambda r: fmt.digits(r["jalali_year"]), lambda r: r["jalali_year"]), "months": num("months_covered"), "bills": num("bills"),
                                "kwh": num("total_kwh"), "avg": num("avg_kwh_per_bill", 1), "avg_month": num("avg_kwh_per_month"), "billed": num("total_billed")}

        def update():
            chart.show(figures.monthly_figure(self.data.rows("analytics_monthly")))
            table.set_rows(*self._split(build_rows(self.data.rows("analytics_yearly"), self._mapping_yearly)))
        self._updaters.append(update)
        return scroll

    def _page_provinces(self) -> ScrollFrame:
        scroll = self._page()
        page = scroll.inner
        chart, table = self._chart_and_table(page, "آمار استان‌ها (روی ستون‌ها کلیک کنید تا مرتب شود)", [
            Column("province", "استان", 110), Column("zone", "اقلیم", 90), Column("customers", "مشترکان", 70), Column("bills", "قبض‌ها", 80),
            Column("kwh", f"کل مصرف ({fmt.UNIT_KWH})", 125), Column("avg", "میانگین هر قبض", 105), Column("res30", "خانگی ۳۰ روزه", 100),
            Column("over", "٪ بالاتر از الگو", 100), Column("unpaid", "وصول‌نشده (ریال)", 140, stretch=True)], height=22, chart_size=(560, 780))
        mapping = {"province": txt("province_fa"), "zone": txt("climate_zone", fmt.climate_fa), "customers": num("customers"), "bills": num("bills"),
                   "kwh": num("total_kwh"), "avg": num("avg_kwh_per_bill", 1), "res30": num("residential_avg_kwh_30d", 1),
                   "over": (lambda r: fmt.percent(r["pct_over_pattern"]), lambda r: r["pct_over_pattern"]), "unpaid": num("unpaid_amount")}

        def update():
            rows = self.data.rows("analytics_province")
            chart.show(figures.province_figure(rows))
            table.set_rows(*self._split(build_rows(rows, mapping)))
        self._updaters.append(update)
        return scroll

    def _page_regions(self) -> ScrollFrame:
        scroll = self._page()
        page = scroll.inner
        page.columnconfigure(0, weight=1)
        self.zone_chart = ChartFrame(page, width=900, height=440)
        self.zone_chart.grid(row=0, column=0, sticky="nsew", pady=(0, 8))
        box = section(page, self.theme, "مناطق")
        box.grid(row=1, column=0, sticky="nsew")
        bar = ttk.Frame(box)
        bar.pack(fill="x", pady=(0, 6))
        RtlLabel(bar, self.theme, "استان:", bg=COLORS["card"]).pack(side="right", padx=(0, 6))
        self.region_filter = ttk.Combobox(bar, state="readonly", justify="right", width=26)
        self.region_filter.pack(side="right")
        self.region_filter.bind("<<ComboboxSelected>>", lambda _e: self._fill_regions())
        self.region_table = DataTable(box, self.theme, [
            Column("area", "منطقه", 130), Column("province", "استان", 110), Column("zone", "اقلیم", 90), Column("customers", "مشترکان", 70), Column("bills", "قبض‌ها", 80),
            Column("avg", "میانگین", 80), Column("sd", "انحراف معیار", 90), Column("median", "میانه", 70), Column("max", "بیشینه", 80),
            Column("unpaid", "وصول‌نشده (ریال)", 140, stretch=True)], height=10)
        self.region_table.pack(fill="both", expand=True)
        self._region_mapping = {"area": txt("area_fa"), "province": txt("province_fa"), "zone": txt("climate_zone", fmt.climate_fa), "customers": num("customers"),
                                "bills": num("bills"), "avg": num("avg_kwh_per_bill", 1), "sd": num("stddev_kwh_per_bill", 1), "median": num("median_kwh_per_bill"),
                                "max": num("max_kwh_per_bill"), "unpaid": num("unpaid_amount")}
        self._updaters.append(self._update_regions)
        return scroll

    def _page_distribution(self) -> ScrollFrame:
        scroll = self._page()
        page = scroll.inner
        page.columnconfigure(0, weight=1)
        self.dist_chart, self.cat_chart = ChartFrame(page, width=900, height=420), ChartFrame(page, width=900, height=400)
        self.dist_chart.grid(row=0, column=0, sticky="nsew", pady=(0, 8))
        self.cat_chart.grid(row=1, column=0, sticky="nsew")

        def update():
            self.dist_chart.show(figures.distribution_figure(self.data.rows("analytics_distribution")))
            self.cat_chart.show(figures.category_figure(self.data.rows("analytics_category"), self.data.category_names))
        self._updaters.append(update)
        return scroll

    def _page_top_customers(self) -> ScrollFrame:
        scroll = self._page()
        page = scroll.inner
        RtlLabel(page, self.theme, ".برای دیدن قبض‌های یک مشترک روی ردیف مدنظر دوبار کلیک کنید", fg=COLORS["muted"]).pack(fill="x", pady=(0, 6))
        box = section(page, self.theme, "پرمصرف‌ترین مشترکان")
        box.pack(fill="both", expand=True)
        self.top_table = DataTable(box, self.theme, [
            Column("rank", "رتبه", 60), Column("id", "شناسه‌ی مشتری", 130), Column("category", "نوع مشترک", 110), Column("area", "منطقه", 160),
            Column("kwh", f"کل مصرف ({fmt.UNIT_KWH})", 140), Column("avg", f"میانگین ماهانه ({fmt.UNIT_KWH})", 150), Column("billed", "جمع صادره (ریال)", 160, stretch=True)],
            height=18, on_open=lambda i: self._open_customer(self._top_rows[i]["customer_id"]))
        self.top_table.pack(fill="both", expand=True)
        self._top_rows: list[dict] = []

        def update():
            names = {r["region_id"]: f"{r['area_fa']} — {r['province_fa']}" for r in self.data.rows("analytics_region")}
            self._top_rows = self.data.rows("analytics_top_customers")
            mapping = {"rank": num("rank_no"), "id": cust(), "category": (lambda r: fmt.category_fa(r["category_code"], self.data.category_names), lambda r: r["category_code"]),
                       "area": (lambda r: names.get(r["region_id"], "—"), lambda r: names.get(r["region_id"], "")), "kwh": num("total_kwh"),
                       "avg": num("avg_monthly_kwh", 1), "billed": num("total_billed")}
            self.top_table.set_rows(*self._split(build_rows(self._top_rows, mapping)))
        self._updaters.append(update)
        return scroll

    def _page_receivables(self) -> ScrollFrame:
        scroll = self._page()
        page = scroll.inner
        self._debtors: list[dict] = []
        chart, table = self._chart_and_table(page, "بدهکاران عمده (دوبار کلیک: مشاهده‌ی قبض‌ها)", [
            Column("rank", "رتبه", 55), Column("id", "شناسه‌ی مشتری", 125), Column("category", "نوع", 90), Column("bills", "قبض معوق", 80),
            Column("amount", "مبلغ معوق (ریال)", 140), Column("oldest", "قدیمی‌ترین سررسید", 130, stretch=True)], height=16,
            on_open=lambda i: self._open_customer(self._debtors[i]["customer_id"]))

        def update():
            chart.show(figures.aging_figure(self.data.rows("analytics_unpaid_aging")))
            self._debtors = self.data.rows("analytics_top_debtors")
            mapping = {"rank": num("rank_no"), "id": cust(), "category": (lambda r: fmt.category_fa(r["category_code"], self.data.category_names), lambda r: r["category_code"]),
                       "bills": num("overdue_bills"), "amount": num("overdue_amount"),
                       "oldest": (lambda r: fmt.jalali_date(r["oldest_due_date"]), lambda r: str(r["oldest_due_date"]))}
            table.set_rows(*self._split(build_rows(self._debtors, mapping)))
        self._updaters.append(update)
        return scroll

    def _page_anomalies(self) -> ScrollFrame:
        scroll = self._page()
        page = scroll.inner
        page.columnconfigure(0, weight=1)
        self.anomaly_chart = ChartFrame(page, width=900, height=420)
        self.anomaly_chart.grid(row=0, column=0, sticky="nsew", pady=(0, 8))
        box = section(page, self.theme, "موارد علامت گذاری شده (بالاترین امتیاز؛ دوبار کلیک: مشاهده‌ی قبض‌ها)")
        box.grid(row=1, column=0, sticky="nsew")
        bar = ttk.Frame(box)
        bar.pack(fill="x", pady=(0, 6))
        RtlLabel(bar, self.theme, "قاعده:", bg=COLORS["card"]).pack(side="right", padx=(0, 6))
        self.rule_filter = ttk.Combobox(bar, state="readonly", justify="right", width=22, values=[t("همه")] + [t(v) for v in fmt.RULE_FA.values()])
        self.rule_filter.current(0)
        self.rule_filter.pack(side="right")
        self.rule_filter.bind("<<ComboboxSelected>>", lambda _e: self._fill_anomalies())
        self.anomaly_table = DataTable(box, self.theme, [
            Column("id", "شناسه‌ی مشتری", 125), Column("period", "دوره", 100), Column("rule", "قاعده", 110), Column("kwh", f"مصرف ({fmt.UNIT_KWH})", 110),
            Column("expected", "مصرف مورد انتظار", 130), Column("ratio", "نسبت", 80), Column("score", "امتیاز", 80, stretch=True)], height=10,
            on_open=lambda i: self._open_customer(self._shown_anomalies[i]["customer_id"]))
        self.anomaly_table.pack(fill="both", expand=True)
        self._shown_anomalies: list[dict] = []
        self._updaters.append(self._update_anomalies)
        return scroll

    def _page_benchmark(self) -> ScrollFrame:
        scroll = self._page()
        page = scroll.inner
        self.bench_info = RtlLabel(page, self.theme, "", fg=COLORS["muted"], wraplength=1000)
        self.bench_info.pack(fill="x", pady=(0, 6))
        split = ttk.Frame(page)
        split.pack(fill="both", expand=True)
        self.bench_chart, self.bench_table = self._chart_and_table(split, "نتایج (میانه‌ی اجراهای گرم)", [
            Column("task", "کار", 130), Column("bills", "تعداد قبض", 90), Column("pandas", "pandas", 90), Column("spark", "Spark", 90), Column("ratio", "pandas ÷ Spark", 100),
            Column("same", "پاسخ یکسان", 80), Column("ram_pandas", "حافظه‌ی pandas", 110), Column("ram_spark", "حافظه‌ی Spark", 110, stretch=True)], height=12)
        box = section(page, self.theme, "اجرای محک (در یک فرایند جدا)")
        box.pack(fill="x", pady=(8, 0))
        self.bench_job = JobPanel(box, self.theme, self.root, "اجرای محک", {"سریع (حدود ۲ دقیقه)": ["--quick"], "کامل (چند ده دقیقه)": []}, "run_benchmark.py",
                                  lambda ok: self._update_benchmark(), self.status, height=6)
        self.bench_job.pack(fill="x")
        self._updaters.append(self._update_benchmark)
        return scroll

    # ------------------------------------------------------------------------------------------ updating
    @staticmethod
    def _split(pair):
        display, sortable = pair
        return display, None, sortable

    def _update_overview(self) -> None:
        cards = {key: text for key, _label, text in admin.kpi_cards(self.data)}
        for key, card in self.tiles.items():
            card.set(fmt.KPI_FA[key][0], cards.get(key, "—"))
        self.run_label.set(admin.run_summary(self.data.run))

    def _update_regions(self) -> None:
        provinces = sorted({r["province_fa"] for r in self.data.rows("analytics_region")})
        self.region_filter.configure(values=[t("همه‌ی استان‌ها")] + [t(p) for p in provinces])
        self._province_names = provinces
        self.region_filter.current(0)
        self.zone_chart.show(figures.zone_seasonal_figure(self.data.rows("analytics_zone_monthly")))
        self._fill_regions()

    def _fill_regions(self) -> None:
        index = self.region_filter.current()
        rows = self.data.rows("analytics_region")
        if index > 0:
            rows = [r for r in rows if r["province_fa"] == self._province_names[index - 1]]
        self.region_table.set_rows(*self._split(build_rows(rows, self._region_mapping)))

    def _update_anomalies(self) -> None:
        rows = self.data.rows("analytics_anomalies")
        self.anomaly_chart.show(figures.anomaly_figure(admin.anomalies_by_rule(rows), self.data.rows("analytics_anomaly_eval")))
        self._fill_anomalies()

    def _fill_anomalies(self) -> None:
        index = self.rule_filter.current()
        rows = self.data.rows("analytics_anomalies")
        if index > 0:
            rule = list(fmt.RULE_FA)[index - 1]
            rows = [r for r in rows if r["rule"] == rule]
        self._shown_anomalies = rows
        mapping = {"id": cust(), "period": (lambda r: fmt.year_month(r["jalali_year"], r["jalali_month"]), lambda r: (r["jalali_year"], r["jalali_month"])),
                   "rule": txt("rule", lambda v: fmt.RULE_FA.get(v, v)), "kwh": num("consumption_kwh"), "expected": num("expected_kwh", 0),
                   "ratio": num("deviation_ratio", 2), "score": num("score", 2)}
        self.anomaly_table.set_rows(*self._split(build_rows(rows, mapping)))

    def _update_benchmark(self) -> None:
        results = admin.load_benchmark(self.benchmark_path)
        if results is None:
            self.bench_info.set("هنوز محکی اجرا نشده است. با دکمه‌ی پایین، محک سریع را اجرا کنید (یا scripts/run_benchmark.py).")
            self.bench_chart.clear()
            self.bench_table.clear()
            return
        env = results.get("environment", {})
        self.bench_info.set(f"دستگاه: {fmt.digits(env.get('cpu_cores_logical', '?'))} هسته، {fmt.digits(env.get('ram_gb', '?'))} گیگابایت حافظه — "
                            f"pandas {fmt.digits(env.get('pandas'))}، pyspark {fmt.digits(env.get('pyspark'))} — "
                            f"{fmt.digits(results.get('repeats', '?'))} اجرا برای هر کار؛ ستون «پاسخ یکسان» نشان می‌دهد دو موتور نتیجه‌ی برابر داده‌اند.")
        from billing_app.benchmark import chart as bench_chart

        self.bench_chart.show(bench_chart.build_figure(results, width=7.5, height=6.0))
        self.bench_table.set_rows(*self._split(build_rows(admin.benchmark_rows(results), {k: (lambda r, k=k: r[k], lambda r, k=k: r[k]) for k in
                                                                                         ("task", "bills", "pandas", "spark", "ratio", "same", "ram_pandas", "ram_spark")})))

    # ------------------------------------------------------------------------------------------ data
    def _connect(self) -> admin.AdminRepository | None:
        if self._admin_repo is not None:
            return self._admin_repo
        try:
            from billing_app.db import connection as db
            from billing_app.domain.tariff import load_tariff

            self._conn = db.connect(self.settings, database=str(self.settings.require("sqlserver.database")), autocommit=True)
            self._admin_repo = admin.AdminRepository(self._conn)
            self._customer_repo = cs.CustomerRepository(self._conn, load_tariff(), cs.snapshot_date(self.settings))
            return self._admin_repo
        except Exception as exc:  # noqa: BLE001
            self._show_banner("اتصال به پایگاه داده برقرار نشد؛ داشبورد خالی است. تنظیمات config/settings.toml و سرویس SQL Server را بررسی کنید و «بارگذاری مجدد» را بزنید.")
            self.status.set(str(exc).splitlines()[0][:160], "error")
            return None

    def reload(self) -> None:
        repo = self._connect()
        if repo is None:
            return
        try:
            self.data = repo.load_all()
        except Exception as exc:  # noqa: BLE001
            self.status.set(f"خواندن جدول‌های تحلیل ناموفق بود: {exc}", "error")
            return
        if self.data.missing and not self.data.has_results:
            self._show_banner("جدول‌های تحلیل هنوز ساخته یا پر نشده‌اند. اگر sql/04_analytics.sql را اجرا کرده‌اید، در «نمای کلی» دکمه‌ی «به‌روزرسانی تحلیل‌ها» را بزنید.")
        elif not self.data.has_results:
            self._show_banner("هنوز تحلیلی اجرا نشده است. در «نمای کلی» دکمه‌ی «به‌روزرسانی تحلیل‌ها» را بزنید.")
        else:
            self._hide_banner()
        failed = 0
        for update in self._updaters:
            try:
                update()
            except Exception as exc:  # noqa: BLE001 - one broken page must not blank the whole dashboard
                failed += 1
                self.status.set(f"نمایش یکی از بخش‌ها ناموفق بود: {type(exc).__name__}: {exc}", "error")
        if self.data.has_results and not failed:  # never paint a success message over an error
            self.status.set(f".داده‌ها خوانده شد ({fmt.number(sum(len(v) for v in self.data.tables.values()))} ردیف از جدول‌های تحلیل)", "ok")

    def _analytics_done(self, success: bool) -> None:
        if success:
            self.reload()

    def _show_banner(self, text: str) -> None:
        self.banner.set(text)
        self.banner.pack(fill="x", padx=12, pady=(8, 0), before=self.notebook)

    def _hide_banner(self) -> None:
        self.banner.pack_forget()

    def quick_search(self) -> None:
        """The header search box: digits are tried as any identifier, anything else as a name; the customer window shows the result."""
        try:
            query = cs.LookupQuery.free_text(self.quick_var.get())
        except cs.InputError as exc:
            self.status.set(str(exc), "error")
            return
        if self._customer_repo is None:
            messagebox.showinfo(t("جستجوی مشترک"), t("اتصال به پایگاه داده برقرار نیست."))
            return
        from billing_app.gui.customer_app import open_customer_window

        open_customer_window(self.root, self.theme, self.settings, self._customer_repo, query=query)
        self.status.set("نتیجه‌ی جستجو در یک پنجره‌ی جدید باز شد.", "ok")

    def _open_customer(self, customer_id: int) -> None:
        if self._customer_repo is None:
            messagebox.showinfo(t("مشاهده‌ی مشترک"), t("اتصال به پایگاه داده برقرار نیست."))
            return
        from billing_app.gui.customer_app import open_customer_window

        open_customer_window(self.root, self.theme, self.settings, self._customer_repo, customer_id)

    def close(self) -> None:
        for job in (getattr(self, "analytics_job", None), getattr(self, "bench_job", None)):
            if job is not None and job.running:
                if not messagebox.askyesno(t("خروج"), t("یک کار پس‌زمینه هنوز در حال اجراست. خارج می‌شوید و آن را متوقف می‌کنید؟")):
                    return
                job.stop()
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
        self.root.destroy()
