"""What the admin's data browser needs from the database: pages of customers and bills, search, filters, sorting, CSV.

``dbo.bills`` holds over a million rows, so nothing here ever loads a table. Every list is read ONE PAGE AT A TIME
(``OFFSET ... FETCH`` on SQL Server) and the total is a separate ``COUNT(*)`` that is only repeated when the filter changes.
Like the customer screen, this layer is READ-ONLY and uses ``?`` placeholders for every value; the only text that is ever
put into SQL is from the fixed whitelists below (sort columns), never from what the admin typed.

The functions take any DB-API connection. The tests run them against SQLite with the same table names; the two dialects
differ only in how a page is cut (``LIMIT/OFFSET`` against ``OFFSET/FETCH``), which ``_paged`` isolates.
"""
from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Iterator, Sequence

from billing_app.app import formatting as fmt
from billing_app.app import search
from billing_app.app.customer_service import as_date
from billing_app.domain import jalali

PAGE_SIZES = (25, 50, 100, 200)
DEFAULT_PAGE_SIZE = 50
EXPORT_LIMIT = 250_000  # rows written to one CSV file; the file says when it was cut
REVERSE_FROM = 20_000  # a page whose first row is at least this deep AND nearer the end is read from the end (see _page_rows)
FETCH_CHUNK = 1000
_ESC = " ESCAPE '\\'"  # LIKE ... ESCAPE '\'  (the same in SQL Server and SQLite)

OVERDUE = "OVERDUE"  # not a stored status: UNPAID and due before the snapshot date (the same rule as Phase 4 and 6)

# Sort keys are the GUI column keys. Each maps to the SQL expression(s) it sorts by; the unique key is always appended last,
# so two rows are never "equal" and the pages neither repeat nor skip a row.
CUSTOMER_SORT = {
    "customer_id": ("c.customer_id",), "name": ("c.full_name_fa",), "category": ("t.name_fa",), "province": ("r.province_fa",),
    "city": ("r.city_fa",), "area": ("r.area_fa",), "bill_identifier": ("c.bill_identifier",), "power": ("c.contract_power_kw",),
    "meter": ("c.meter_type",), "install": ("c.install_date",),
}
CUSTOMER_TIEBREAK = ("c.customer_id",)
CUSTOMER_DEFAULT_SORT = ("customer_id", False)
BILL_SORT = {
    "period": ("b.jalali_year", "b.jalali_month"), "customer_id": ("b.customer_id",), "kwh": ("b.consumption_kwh",),
    "total": ("b.total_amount",), "payable": ("b.payable_amount",), "due": ("b.due_date",), "status": ("b.payment_status",),
    "paid": ("b.payment_date",),
}
BILL_TIEBREAK = ("b.customer_id", "b.jalali_year", "b.jalali_month")  # the table's unique key
BILL_DEFAULT_SORT = ("period", True)  # newest first; matches IX_bills_period read backwards, so it needs no sort step


# ------------------------------------------------------------------------------------------------ requests and results
@dataclass(frozen=True)
class PageRequest:
    page: int = 1
    page_size: int = DEFAULT_PAGE_SIZE
    sort_key: str | None = None  # a key of CUSTOMER_SORT / BILL_SORT; anything else means "the default order"
    descending: bool = False


@dataclass(frozen=True)
class CustomerFilter:
    text: str = ""
    province: str | None = None
    category_code: str | None = None


@dataclass(frozen=True)
class BillFilter:
    text: str = ""
    status: str | None = None  # PAID_ON_TIME / PAID_LATE / UNPAID / SETTLED / OVERDUE
    year: int | None = None
    month: int | None = None
    province: str | None = None
    category_code: str | None = None


@dataclass(frozen=True)
class Page:
    rows: list[dict]
    total: int
    page: int
    page_size: int
    sort: tuple[str, bool]  # the order that was really used: (key, descending)

    @property
    def pages(self) -> int:
        return max(1, math.ceil(self.total / self.page_size))

    @property
    def first_row(self) -> int:
        """1-based number of the first row shown (0 when there are none)."""
        return (self.page - 1) * self.page_size + 1 if self.rows else 0

    @property
    def last_row(self) -> int:
        return self.first_row + len(self.rows) - 1 if self.rows else 0


@dataclass(frozen=True)
class Lookups:
    """The values the filter boxes offer."""

    provinces: tuple[str, ...] = ()
    categories: tuple[tuple[str, str], ...] = ()  # (code, Persian name)
    years: tuple[int, ...] = ()  # newest first


@dataclass
class ExportResult:
    path: Path
    rows: int
    truncated: bool
    columns: list[str] = field(default_factory=list)


def detect_dialect(conn) -> str:
    """'sqlite' for the test stand-in, otherwise 'mssql'."""
    return "sqlite" if (type(conn).__module__ or "").startswith("sqlite3") else "mssql"


def clamp_page(page: int, total: int, page_size: int) -> int:
    return min(max(1, int(page)), max(1, math.ceil(total / max(1, page_size))))


def clean_page_size(value: int) -> int:
    return int(value) if int(value) in PAGE_SIZES else DEFAULT_PAGE_SIZE


def describe_page(page: Page) -> str:
    """'نمایش ۵۱ تا ۱۰۰ از ۱٬۲۰۰٬۰۰۰' (or the 'nothing found' text)."""
    if page.total == 0:
        return "موردی پیدا نشد."
    return f"نمایش {fmt.number(page.first_row)} تا {fmt.number(page.last_row)} از {fmt.number(page.total)}"


# ------------------------------------------------------------------------------------------------ WHERE builders
def _is_digits(token: str) -> bool:
    return token.isascii() and token.isdigit()


def _customer_where(flt: CustomerFilter) -> tuple[str, list]:
    clauses: list[str] = []
    params: list = []
    for token in search.tokens(flt.text):  # every word must match something: (name OR address OR ...) AND (...)
        options: list[str] = []
        if _is_digits(token):
            id_range = search.id_prefix_range(token)
            if id_range:
                options.append("c.customer_id BETWEEN ? AND ?")  # a key range: the database seeks instead of scanning
                params.extend(id_range)
            options.append(f"c.bill_identifier LIKE ?{_ESC}")
            params.append(search.like_escape(token) + "%")
        for variant in search.text_variants(token):  # addresses hold Persian digits, IDs Latin ones
            for column in ("c.full_name_fa", "c.address_fa", "c.meter_serial"):
                options.append(f"{column} LIKE ?{_ESC}")
                params.append("%" + search.like_escape(variant) + "%")
        clauses.append("(" + " OR ".join(options) + ")")
    if flt.province:
        clauses.append("r.province_fa = ?")
        params.append(flt.province)
    if flt.category_code:
        clauses.append("c.category_code = ?")
        params.append(flt.category_code)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def _bill_where(flt: BillFilter, as_of: date) -> tuple[str, list]:
    clauses: list[str] = []
    params: list = []
    for token in search.tokens(flt.text):
        options: list[str] = []
        if _is_digits(token):
            id_range = search.id_prefix_range(token)
            if id_range:
                options.append("b.customer_id BETWEEN ? AND ?")
                params.extend(id_range)
            if len(token) >= 8:  # long digit strings are the printed payment ID or the bill identifier
                options.append(f"b.payment_identifier LIKE ?{_ESC}")
                params.append(search.like_escape(token) + "%")
                options.append(f"b.customer_id IN (SELECT c.customer_id FROM dbo.customers AS c WHERE c.bill_identifier LIKE ?{_ESC})")
                params.append(search.like_escape(token) + "%")
            if not options:
                options.append("1 = 0")  # digits that cannot be an ID or an identifier
        else:  # a word: a customer's name; the bills of every customer whose name contains it
            for variant in search.text_variants(token):
                options.append(f"b.customer_id IN (SELECT c.customer_id FROM dbo.customers AS c WHERE c.full_name_fa LIKE ?{_ESC})")
                params.append("%" + search.like_escape(variant) + "%")
        clauses.append("(" + " OR ".join(options) + ")")
    if flt.status == OVERDUE:
        clauses.append("b.payment_status = 'UNPAID' AND b.due_date < ?")
        params.append(as_of.isoformat())
    elif flt.status:
        clauses.append("b.payment_status = ?")
        params.append(flt.status)
    if flt.year:
        clauses.append("b.jalali_year = ?")
        params.append(int(flt.year))
    if flt.month:
        clauses.append("b.jalali_month = ?")
        params.append(int(flt.month))
    if flt.province or flt.category_code:
        inner, inner_params = ["c.customer_id = b.customer_id"], []
        if flt.province:
            inner.append("r.province_fa = ?")
            inner_params.append(flt.province)
        if flt.category_code:
            inner.append("c.category_code = ?")
            inner_params.append(flt.category_code)
        clauses.append("EXISTS (SELECT 1 FROM dbo.customers AS c JOIN dbo.regions AS r ON r.region_id = c.region_id WHERE " + " AND ".join(inner) + ")")
        params.extend(inner_params)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def _order_columns(sort_map: dict, tiebreak: Sequence[str], default: tuple[str, bool], request: PageRequest) -> tuple[list[str], tuple[str, bool]]:
    """([columns to sort by, ending with the unique key], (key, descending)). Only whitelisted names are ever returned."""
    if request.sort_key in sort_map:
        key, descending = request.sort_key, bool(request.descending)
    else:
        key, descending = default
    return list(sort_map[key]) + [c for c in tiebreak if c not in sort_map[key]], (key, descending)


def _order_text(columns: Sequence[str], descending: bool) -> str:
    direction = "DESC" if descending else "ASC"
    return ", ".join(f"{column} {direction}" for column in columns)


def _order_by(sort_map: dict, tiebreak: Sequence[str], default: tuple[str, bool], request: PageRequest) -> tuple[str, tuple[str, bool]]:
    """(ORDER BY text, (key, descending))."""
    columns, used = _order_columns(sort_map, tiebreak, default, request)
    return _order_text(columns, used[1]), used


# ------------------------------------------------------------------------------------------------ SQL text
CUSTOMER_KEYS = ("customer_id", "full_name_fa", "category_code", "category_name", "province_fa", "city_fa", "area_fa", "address_fa",
                 "bill_identifier", "phase", "amperage", "contract_power_kw", "meter_type", "meter_serial", "install_date",
                 "household_count", "climate_zone")
_CUSTOMER_SELECT = ("SELECT c.customer_id, c.full_name_fa, c.category_code, t.name_fa, r.province_fa, r.city_fa, r.area_fa, c.address_fa, "
                    "c.bill_identifier, c.phase, c.amperage, c.contract_power_kw, c.meter_type, c.meter_serial, c.install_date, "
                    "c.household_count, r.climate_zone")
_CUSTOMER_FROM = (" FROM dbo.customers AS c JOIN dbo.regions AS r ON r.region_id = c.region_id "
                  "JOIN dbo.tariff_categories AS t ON t.category_code = c.category_code")

BILL_KEYS = ("bill_id", "customer_id", "jalali_year", "jalali_month", "period_start", "period_end", "period_days", "reading_type",
             "previous_reading", "current_reading", "consumption_kwh", "total_amount", "previous_credit", "payable_amount",
             "payment_status", "payment_identifier", "due_date", "payment_date")
_BILL_SELECT = "SELECT " + ", ".join(f"b.{key}" for key in BILL_KEYS)
_BILL_FROM = " FROM dbo.bills AS b"
_BILL_EXPORT_SELECT = _BILL_SELECT + ", c.full_name_fa, r.province_fa, t.name_fa"
_BILL_EXPORT_FROM = (_BILL_FROM + " JOIN dbo.customers AS c ON c.customer_id = b.customer_id JOIN dbo.regions AS r ON r.region_id = c.region_id "
                     "JOIN dbo.tariff_categories AS t ON t.category_code = c.category_code")
_DATE_KEYS = ("install_date", "period_start", "period_end", "due_date", "payment_date")
_TEXT_KEYS = {"full_name_fa", "category_code", "category_name", "province_fa", "city_fa", "area_fa", "address_fa", "bill_identifier", "meter_type",
              "meter_serial", "climate_zone", "reading_type", "payment_status", "payment_identifier", "customer_name"}


def _convert(row: dict) -> dict:
    """Plain Python values: ints are ints (Decimal/str from some drivers), dates are ``date``, text stays text."""
    for key, value in row.items():
        if key in _DATE_KEYS:
            row[key] = as_date(value)
        elif value is not None and key not in _TEXT_KEYS:
            row[key] = int(value)
    return row


class BrowseRepository:
    """Paged lookups over customers and bills. ``as_of`` is the dataset's snapshot date (decides which unpaid bills are overdue)."""

    def __init__(self, conn, as_of: date, dialect: str | None = None) -> None:
        self.conn, self.as_of = conn, as_of
        self.dialect = dialect or detect_dialect(conn)
        self.reverse_from = REVERSE_FROM

    # ---- plumbing
    def _paged(self, select: str, source: str, order: str, offset: int, size: int) -> tuple[str, list]:
        if self.dialect == "sqlite":
            return f"{select}{source} ORDER BY {order} LIMIT ? OFFSET ?", [size, offset]
        return f"{select}{source} ORDER BY {order} OFFSET ? ROWS FETCH NEXT ? ROWS ONLY", [offset, size]

    def _page_rows(self, select: str, source: str, params: list, columns: Sequence[str], descending: bool, page: int, size: int, total: int,
                   keys: Sequence[str]) -> list[dict]:
        """The rows of one page. OFFSET makes the database walk past every earlier row, so the LAST pages of a million rows would be the slowest.
        A page nearer the end than the start is therefore read from the end: reverse the order, skip only the few rows that come after the
        page, take the page, and turn it round. The order is total (the unique key is always last), so both ways give the same rows."""
        offset = (page - 1) * size
        count = min(size, total - offset)
        after = total - offset - count
        if count > 0 and offset >= self.reverse_from and after < offset:
            sql, extra = self._paged(select, source, _order_text(columns, not descending), after, count)
            rows = self._read(sql, params + extra, keys)
            rows.reverse()
            return rows
        sql, extra = self._paged(select, source, _order_text(columns, descending), offset, size)
        return self._read(sql, params + extra, keys)

    def _count(self, source: str, params: list) -> int:
        row = self.conn.cursor().execute(f"SELECT COUNT(*){source}", params).fetchone()
        return int(tuple(row)[0])

    def _read(self, sql: str, params: list, keys: Sequence[str]) -> list[dict]:
        cursor = self.conn.cursor().execute(sql, params)
        return [_convert(dict(zip(keys, tuple(raw)))) for raw in cursor.fetchall()]

    def _stream(self, sql: str, params: list, keys: Sequence[str]) -> Iterator[dict]:
        cursor = self.conn.cursor().execute(sql, params)
        while True:
            chunk = cursor.fetchmany(FETCH_CHUNK)
            if not chunk:
                return
            for raw in chunk:
                yield _convert(dict(zip(keys, tuple(raw))))

    # ---- filter boxes
    def lookups(self) -> Lookups:
        cursor = self.conn.cursor()
        parts: dict[str, tuple] = {}
        queries = {
            "provinces": "SELECT DISTINCT province_fa FROM dbo.regions ORDER BY province_fa",
            "categories": "SELECT category_code, name_fa FROM dbo.tariff_categories ORDER BY category_code",
            "years": "SELECT DISTINCT jalali_year FROM dbo.bills ORDER BY jalali_year DESC",
        }
        for name, sql in queries.items():
            try:
                parts[name] = tuple(tuple(r) for r in cursor.execute(sql).fetchall())
            except Exception:  # noqa: BLE001 - one missing table must not stop the others (the page still works without that filter)
                parts[name] = ()
        return Lookups(tuple(r[0] for r in parts["provinces"]), tuple((r[0], r[1]) for r in parts["categories"]), tuple(int(r[0]) for r in parts["years"]))

    # ---- customers
    def customers(self, flt: CustomerFilter, request: PageRequest, known_total: int | None = None) -> Page:
        """One page. Pass ``known_total`` (from the previous page of the SAME filter) to skip the COUNT."""
        where, params = _customer_where(flt)
        columns, used = _order_columns(CUSTOMER_SORT, CUSTOMER_TIEBREAK, CUSTOMER_DEFAULT_SORT, request)
        size = clean_page_size(request.page_size)
        total = self._count(_CUSTOMER_FROM + where, params) if known_total is None else int(known_total)
        page = clamp_page(request.page, total, size)
        if total == 0:
            return Page([], 0, 1, size, used)
        rows = self._page_rows(_CUSTOMER_SELECT, _CUSTOMER_FROM + where, params, columns, used[1], page, size, total, CUSTOMER_KEYS)
        return Page(rows, total, page, size, used)

    def iter_customers(self, flt: CustomerFilter, request: PageRequest, limit: int = EXPORT_LIMIT) -> Iterator[dict]:
        where, params = _customer_where(flt)
        order, _ = _order_by(CUSTOMER_SORT, CUSTOMER_TIEBREAK, CUSTOMER_DEFAULT_SORT, request)
        sql, extra = self._paged(_CUSTOMER_SELECT, _CUSTOMER_FROM + where, order, 0, limit)
        return self._stream(sql, params + extra, CUSTOMER_KEYS)

    # ---- bills
    def bills(self, flt: BillFilter, request: PageRequest, known_total: int | None = None) -> Page:
        where, params = _bill_where(flt, self.as_of)
        columns, used = _order_columns(BILL_SORT, BILL_TIEBREAK, BILL_DEFAULT_SORT, request)
        size = clean_page_size(request.page_size)
        total = self._count(_BILL_FROM + where, params) if known_total is None else int(known_total)
        page = clamp_page(request.page, total, size)
        if total == 0:
            return Page([], 0, 1, size, used)
        rows = self._page_rows(_BILL_SELECT, _BILL_FROM + where, params, columns, used[1], page, size, total, BILL_KEYS)
        self._attach_customers(rows)
        for row in rows:
            row["overdue"] = row["payment_status"] == "UNPAID" and row["due_date"] < self.as_of
        return Page(rows, total, page, size, used)

    def _attach_customers(self, rows: list[dict]) -> None:
        """Add the customer's name, province and category to each bill: one query for the whole page, not one per row."""
        ids = sorted({row["customer_id"] for row in rows})
        names: dict[int, tuple] = {}
        for start in range(0, len(ids), 500):  # stays far below SQL Server's limit of 2100 parameters
            chunk = ids[start:start + 500]
            marks = ", ".join("?" for _ in chunk)
            sql = ("SELECT c.customer_id, c.full_name_fa, r.province_fa, t.name_fa FROM dbo.customers AS c "
                   "JOIN dbo.regions AS r ON r.region_id = c.region_id JOIN dbo.tariff_categories AS t ON t.category_code = c.category_code "
                   f"WHERE c.customer_id IN ({marks})")
            for raw in self.conn.cursor().execute(sql, chunk).fetchall():
                values = tuple(raw)
                names[int(values[0])] = values[1:]
        for row in rows:
            row["customer_name"], row["province_fa"], row["category_name"] = names.get(row["customer_id"], ("", "", ""))

    def iter_bills(self, flt: BillFilter, request: PageRequest, limit: int = EXPORT_LIMIT) -> Iterator[dict]:
        where, params = _bill_where(flt, self.as_of)
        order, _ = _order_by(BILL_SORT, BILL_TIEBREAK, BILL_DEFAULT_SORT, request)
        sql, extra = self._paged(_BILL_EXPORT_SELECT, _BILL_EXPORT_FROM + where, order, 0, limit)
        keys = BILL_KEYS + ("customer_name", "province_fa", "category_name")
        for row in self._stream(sql, params + extra, keys):
            row["overdue"] = row["payment_status"] == "UNPAID" and row["due_date"] < self.as_of
            yield row

    # ---- tariffs
    def tariff_rows(self) -> list[dict]:
        keys = ("category_code", "category_name", "tariff_code", "tier_no", "from_kwh", "to_kwh", "rate_rial", "source")
        sql = ("SELECT t.category_code, c.name_fa, c.tariff_code, t.tier_no, t.from_kwh, t.to_kwh, t.rate_rial, t.source "
               "FROM dbo.tariff_tiers AS t JOIN dbo.tariff_categories AS c ON c.category_code = t.category_code ORDER BY t.category_code, t.tier_no")
        rows = []
        for raw in self.conn.cursor().execute(sql).fetchall():
            row = dict(zip(keys, tuple(raw)))
            for key in ("tier_no", "from_kwh", "rate_rial"):
                row[key] = int(row[key])
            row["to_kwh"] = None if row["to_kwh"] is None else int(row["to_kwh"])
            rows.append(row)
        return rows

    # ---- CSV
    def export_customers(self, path: Path, flt: CustomerFilter, request: PageRequest, limit: int = EXPORT_LIMIT) -> ExportResult:
        return _write_csv(path, CUSTOMER_EXPORT_COLUMNS, self.iter_customers(flt, request, limit + 1), customer_csv_row, limit)

    def export_bills(self, path: Path, flt: BillFilter, request: PageRequest, limit: int = EXPORT_LIMIT) -> ExportResult:
        return _write_csv(path, BILL_EXPORT_COLUMNS, self.iter_bills(flt, request, limit + 1), bill_csv_row, limit)


# ------------------------------------------------------------------------------------------------ CSV
CUSTOMER_EXPORT_COLUMNS = ["شناسه مشتری", "نام", "نوع مشترک", "استان", "شهر", "منطقه", "آدرس", "شناسه قبض", "فاز", "آمپر",
                           "قدرت قراردادی (کیلووات)", "نوع کنتور", "شماره کنتور", "تاریخ نصب", "تعداد خانوار"]
BILL_EXPORT_COLUMNS = ["شناسه مشتری", "نام مشترک", "استان", "نوع مشترک", "دوره", "شروع دوره", "پایان دوره", "تعداد روز", "قرائت قبلی",
                       "قرائت فعلی", "مصرف (کیلووات‌ساعت)", "جمع دوره (ریال)", "بستانکاری قبلی (ریال)", "قابل پرداخت (ریال)", "وضعیت",
                       "معوق", "شناسه پرداخت", "سررسید", "تاریخ پرداخت"]


def jalali_ascii(value: date | None) -> str:
    """'1405/08/12' with Latin digits (a CSV is read by Excel and scripts, not by eye: the cells stay numbers and sortable text)."""
    return "" if value is None else str(jalali.from_gregorian(value))


def customer_csv_row(row: dict) -> list:
    return [row["customer_id"], row["full_name_fa"], row["category_name"], row["province_fa"], row["city_fa"], row["area_fa"], row["address_fa"],
            row["bill_identifier"], row["phase"], row["amperage"], row["contract_power_kw"], fmt.METER_FA.get(row["meter_type"], row["meter_type"]),
            row["meter_serial"], jalali_ascii(row["install_date"]), "" if row["household_count"] is None else row["household_count"]]


def bill_csv_row(row: dict) -> list:
    return [row["customer_id"], row["customer_name"], row["province_fa"], row["category_name"], f"{row['jalali_year']:04d}/{row['jalali_month']:02d}",
            jalali_ascii(row["period_start"]), jalali_ascii(row["period_end"]), row["period_days"], row["previous_reading"], row["current_reading"],
            row["consumption_kwh"], row["total_amount"], row["previous_credit"], row["payable_amount"], fmt.status_fa(row["payment_status"]),
            "بله" if row["overdue"] else "خیر", row["payment_identifier"] or "", jalali_ascii(row["due_date"]), jalali_ascii(row["payment_date"])]


def _write_csv(path: Path, columns: list[str], rows: Iterator[dict], to_cells, limit: int) -> ExportResult:
    """Stream ``rows`` into a UTF-8 (with BOM, so Excel shows Persian correctly) CSV; stop at ``limit`` and say so."""
    path = Path(path)
    count, truncated = 0, False
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        for row in rows:
            if count >= limit:
                truncated = True
                break
            writer.writerow(to_cells(row))
            count += 1
    return ExportResult(path, count, truncated, columns)
