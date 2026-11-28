"""What the customer screen needs from the database, with no GUI in it.

The screen is READ-ONLY on purpose: it only runs indexed SELECTs against ``dbo.customers`` / ``dbo.bills`` (the bills
table is clustered on customer_id, so "this customer's history" is one range scan). Nothing is ever written, so the
customer interface cannot make SQL Server disagree with the Parquet files or the checksums verified in Phase 3.

Every query uses a ``?`` placeholder, never string formatting, so a typed customer ID can never become SQL.
The functions take any DB-API connection; the tests run them against SQLite with the same table and column names.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from datetime import date, datetime
from decimal import Decimal

from billing_app.db.rows import BILL_COLUMNS
from billing_app.domain import billing
from billing_app.domain.billing import Bill, BillingError
from billing_app.domain.tariff import Tariff
from billing_app.gui import rtl

MIN_CUSTOMER_ID = 1_000_000_000
MAX_CUSTOMER_ID = 9_999_999_999


class InputError(ValueError):
    """Something the user typed is wrong. The message is Persian and meant to be shown as it is."""


# ------------------------------------------------------------------------------------------------ input
def parse_customer_id(text: str) -> int:
    """'۱۲۳۴۵۶۷۸۹۰' / '1234567890' / '1234-567-890' -> 1234567890, or InputError."""
    cleaned = rtl.to_ascii_digits(str(text or "")).replace(" ", "").replace("-", "").replace("\u200c", "").replace("\u066c", "").replace(",", "")
    if not cleaned:
        raise InputError(".شناسه مشتری را وارد کنید")
    if not cleaned.isdigit():
        raise InputError(".شناسه مشتری فقط می‌تواند عدد باشد")
    value = int(cleaned)
    if len(cleaned) != 10 or not MIN_CUSTOMER_ID <= value <= MAX_CUSTOMER_ID:
        raise InputError(".شناسه مشتری باید ۱۰ رقم باشد")
    return value


def parse_positive_int(text: str, name: str, minimum: int = 0, maximum: int | None = None) -> int:
    cleaned = rtl.to_ascii_digits(str(text or "")).replace(" ", "").replace("\u066c", "").replace(",", "")
    if not cleaned or not cleaned.isdigit():
        raise InputError(f".{name} باید یک عدد صحیح باشد")
    value = int(cleaned)
    if value < minimum or (maximum is not None and value > maximum):
        upper = "" if maximum is None else f" و حداکثر {rtl.to_persian_digits(str(maximum))}"
        raise InputError(f".{name} باید حداقل {rtl.to_persian_digits(str(minimum))}{upper} باشد")
    return value


# ------------------------------------------------------------------------------------------------ models
@dataclass(frozen=True)
class CustomerInfo:
    customer_id: int
    full_name: str
    address: str
    region_id: int
    category_code: str
    category_name: str
    tariff_code: str | None
    bill_identifier: str
    phase: int
    amperage: int
    contract_power_kw: int
    meter_type: str
    meter_serial: str
    install_date: date
    household_count: int | None
    province: str
    city: str
    area: str
    company: str
    climate_zone: str
    pattern_kwh: int


@dataclass(frozen=True)
class BillRecord:
    """One row of dbo.bills. The fields are exactly BILL_COLUMNS (a unit test keeps them in step)."""

    bill_id: int
    customer_id: int
    jalali_year: int
    jalali_month: int
    period_start: date
    period_end: date
    period_days: int
    reading_type: str
    previous_reading: int
    current_reading: int
    consumption_kwh: int
    normalized_kwh_30: int
    consumption_charge: int
    subscription_fee: int
    fuel_cost: int
    vat: int
    levy: int
    insurance: int
    taxes_and_fees: int
    total_amount: int
    previous_credit: int
    payable_amount: int
    rounding_remainder: int
    payment_status: str
    payment_identifier: str | None
    due_date: date
    payment_date: date | None

    @property
    def key(self) -> tuple[int, int]:
        return self.jalali_year, self.jalali_month


@dataclass(frozen=True)
class TierRow:
    tier_no: int
    from_kwh: int
    to_kwh: int | None
    rate_rial: int
    kwh_30d: int
    amount_30d: int


@dataclass(frozen=True)
class BillDetail:
    record: BillRecord
    tiers: tuple[TierRow, ...]
    monthly_amount_30d: int
    recomputed: bool  # True: re-calculating from the two meter readings gives every stored amount to the rial
    mismatches: tuple[str, ...]
    overdue: bool
    days_overdue: int
    daily_kwh: float = 0.0  # average consumption per day of this period
    change_vs_previous_pct: float | None = None  # 30-day consumption compared with the previous bill (None: no previous bill)
    paid_days_late: int = 0  # days between the due date and the payment, for bills paid late


@dataclass(frozen=True)
class CustomerSummary:
    bill_count: int
    first_period: tuple[int, int] | None
    last_period: tuple[int, int] | None
    avg_kwh: float
    total_kwh: int
    total_billed: int
    unpaid_count: int
    unpaid_amount: int
    overdue_count: int
    overdue_amount: int


@dataclass
class Estimate:
    bill: Bill
    category_name: str = ""
    notes: list[str] = field(default_factory=list)


# ------------------------------------------------------------------------------------------------ lookup input
_NAME_MAP = str.maketrans({"\u064a": "\u06cc", "\u0649": "\u06cc", "\u0643": "\u06a9", "\u0629": "\u0647"})
_NAME_DROP = dict.fromkeys([0x200C, 0x200D, 0x0640, *range(0x064B, 0x0653), 0x0670, 0x200E, 0x200F], None)
MIN_NAME_CHARS = 2
MAX_NAME_TOKENS = 6


def normalize_name(text: str) -> str:
    """'نیك‌پور  علي' -> 'نیکپور علی': Arabic yeh/kaf mapped to Persian, joiners and diacritics removed, spaces collapsed."""
    return " ".join(str(text or "").translate(_NAME_MAP).translate(_NAME_DROP).split())


def _escape_like(token: str) -> str:
    return token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("[", "\\[")


def _digits_only(text: str, label: str, *, minimum: int, maximum: int) -> str | None:
    cleaned = rtl.to_ascii_digits(str(text or "")).replace(" ", "").replace("-", "").replace("\u066c", "").replace(",", "").replace("\u200c", "")
    if not cleaned:
        return None
    if not cleaned.isdigit():
        raise InputError(f".{label} فقط می‌تواند عدد باشد")
    if not minimum <= len(cleaned) <= maximum:
        raise InputError(f".{label} باید {rtl.to_persian_digits(str(maximum))} رقم باشد" if minimum == maximum else
                         f".{label} باید بین {rtl.to_persian_digits(str(minimum))} تا {rtl.to_persian_digits(str(maximum))} رقم باشد")
    return cleaned


@dataclass(frozen=True)
class LookupQuery:
    """What the person typed, already cleaned. Every filled value must match the same customer."""

    customer_id: int | None = None
    bill_identifier: str | None = None
    payment_identifier: str | None = None
    meter_serial: str | None = None
    name: str | None = None
    province: str | None = None
    any_identifier: str | None = None  # the admin's single search box

    @property
    def name_tokens(self) -> tuple[str, ...]:
        return tuple(self.name.split()) if self.name else ()

    @property
    def has_identifier(self) -> bool:
        return any((self.customer_id, self.bill_identifier, self.payment_identifier, self.meter_serial, self.any_identifier))

    @property
    def is_name_only(self) -> bool:
        return bool(self.name) and not self.has_identifier

    @classmethod
    def free_text(cls, text: str) -> "LookupQuery":
        """One search box: digits are tried as any of the four identifiers, anything else as a name."""
        compact = rtl.to_ascii_digits(str(text or "")).replace(" ", "").replace("-", "").replace("\u066c", "").replace(",", "")
        if not compact:
            raise InputError(".برای جستجو، نام یا یکی از شناسه‌ها را وارد کنید")
        if compact.isdigit():
            if len(compact) > 20:
                raise InputError(".این عدد برای هر شناسه‌ای بیش از حد طولانی است")
            return cls(any_identifier=compact)
        return parse_lookup(name=text)


def parse_lookup(*, customer_id: str = "", bill_identifier: str = "", payment_identifier: str = "", meter_serial: str = "", name: str = "",
                 province: str = "", name_only_allowed: bool = True) -> LookupQuery:
    """Validate and clean the lookup form. Raises InputError with a Persian message for the first problem."""
    cid = None
    if customer_id and str(customer_id).strip():
        cid = parse_customer_id(customer_id)
    bill = _digits_only(bill_identifier, "شناسه‌ی قبض", minimum=6, maximum=13)
    payment = _digits_only(payment_identifier, "شناسه‌ی پرداخت", minimum=6, maximum=13)
    meter = rtl.to_ascii_digits(str(meter_serial or "")).replace(" ", "").replace("-", "").upper() or None
    if meter is not None and (not meter.isalnum() or not 4 <= len(meter) <= 20):
        raise InputError(".شماره‌ی کنتور باید ۴ تا ۲۰ حرف یا رقم لاتین باشد")
    cleaned_name = normalize_name(name) or None
    if cleaned_name is not None:
        if len(cleaned_name.replace(" ", "")) < MIN_NAME_CHARS:
            raise InputError(".نام باید حداقل ۲ حرف داشته باشد")
        if len(cleaned_name.split()) > MAX_NAME_TOKENS:
            raise InputError(".نام بیش از حد طولانی است")
    chosen_province = (province or "").strip() or None
    query = LookupQuery(cid, bill, payment, meter, cleaned_name, chosen_province)
    if not any((cid, bill, payment, meter, cleaned_name)):
        raise InputError(".حداقل یکی از مشخصات (شناسه‌ی قبض، شناسه‌ی پرداخت، شناسه‌ی مشتری، شماره‌ی کنتور یا نام) را وارد کنید")
    if query.is_name_only and not name_only_allowed:
        raise InputError(".علاوه بر نام، حداقل یکی از مشخصات (شناسه‌ی قبض، شناسه‌ی پرداخت، شناسه‌ی مشتری یا شماره‌ی کنتور) را وارد کنید")
    return query


@dataclass(frozen=True)
class LookupResult:
    customers: list
    truncated: bool = False
    focus_bill: tuple[int, int] | None = None  # (year, month) of the bill the payment identifier points at


def _customer_from_row(row) -> "CustomerInfo":
    (cid, name, address, region_id, category, category_name, tariff_code, bill_identifier, phase, amperage, power,
     meter_type, meter_serial, install_date, households, province, city, area, company, zone, pattern) = tuple(row)
    return CustomerInfo(
        int(cid), name, address, int(region_id), category, category_name, tariff_code, bill_identifier, int(phase),
        int(amperage), int(power), meter_type, meter_serial, as_date(install_date), _int(households), province,
        city, area, company, zone, int(pattern),
    )


# ------------------------------------------------------------------------------------------------ conversions
def as_date(value) -> date | None:
    if value is None or isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    return date.fromisoformat(str(value)[:10])


def _int(value):
    return None if value is None else int(value)


def _num(value):
    return float(value) if isinstance(value, Decimal) else value


_CUSTOMER_SELECT = """
SELECT c.customer_id, c.full_name_fa, c.address_fa, c.region_id, c.category_code, t.name_fa, t.tariff_code,
       c.bill_identifier, c.phase, c.amperage, c.contract_power_kw, c.meter_type, c.meter_serial, c.install_date,
       c.household_count, r.province_fa, r.city_fa, r.area_fa, r.distribution_company_fa, r.climate_zone,
       r.consumption_pattern_kwh
FROM dbo.customers AS c
JOIN dbo.regions AS r ON r.region_id = c.region_id
JOIN dbo.tariff_categories AS t ON t.category_code = c.category_code
"""
_CUSTOMER_SQL = _CUSTOMER_SELECT + "WHERE c.customer_id = ?"
# Names are compared after dropping zero-width non-joiners and mapping the Arabic forms of yeh / kaf to the Persian ones
# on BOTH sides, so "نیک‌پور", "نیک پور" and "نیكپور" all find the same customer. Every value is a parameter (portable, injection-proof).
_NORMALIZED_NAME = "REPLACE(REPLACE(REPLACE(c.full_name_fa, ?, ?), ?, ?), ?, ?)"
_NAME_NORMALIZER_PARAMS = ("\u200c", "", "\u064a", "\u06cc", "\u0643", "\u06a9")
_BILLS_SQL = f"SELECT {', '.join(BILL_COLUMNS)} FROM dbo.bills WHERE customer_id = ? ORDER BY jalali_year, jalali_month"
_RECOMPUTED_FIELDS = (
    "consumption_kwh", "normalized_kwh_30", "consumption_charge", "subscription_fee", "fuel_cost", "vat", "levy",
    "insurance", "taxes_and_fees", "total_amount", "payable_amount", "rounding_remainder",
)


class CustomerRepository:
    """Lookups for one customer. ``as_of`` is the snapshot date that decides whether an unpaid bill is overdue."""

    def __init__(self, conn, tariff: Tariff, as_of: date) -> None:
        self.conn = conn
        self.tariff = tariff
        self.as_of = as_of

    # ---- queries
    def find_customer(self, customer_id: int) -> CustomerInfo | None:
        row = self.conn.cursor().execute(_CUSTOMER_SQL, (int(customer_id),)).fetchone()
        return None if row is None else _customer_from_row(row)

    def provinces(self) -> list[str]:
        """Province names for the narrowing drop-down of the name search."""
        cursor = self.conn.cursor().execute("SELECT DISTINCT province_fa FROM dbo.regions ORDER BY province_fa")
        return [tuple(r)[0] for r in cursor.fetchall()]

    def sample_customers(self, limit: int = 12) -> list[CustomerInfo]:
        """A few real customers (lowest ID first) for the demo button: shows a visitor what to type."""
        cursor = self.conn.cursor().execute(_CUSTOMER_SELECT + "ORDER BY c.customer_id")
        return [_customer_from_row(r) for r in cursor.fetchmany(limit)]

    def find_customers(self, query: "LookupQuery", limit: int = 50) -> "LookupResult":
        """Customers matching EVERY value of the query (so a name plus a bill identifier verifies that the two belong together).

        At most ``limit`` customers are returned; ``truncated`` says there were more. The payment identifier belongs to one
        bill, so it also tells which bill the customer was looking for (``focus_bill``)."""
        clauses: list[str] = []
        params: list = []
        focus: tuple[int, int] | None = None
        if query.customer_id is not None:
            clauses.append("c.customer_id = ?")
            params.append(query.customer_id)
        if query.bill_identifier:
            clauses.append("c.bill_identifier = ?")
            params.append(query.bill_identifier)
        if query.meter_serial:
            clauses.append("c.meter_serial = ?")
            params.append(query.meter_serial)
        if query.payment_identifier:
            found = self._resolve_payment_identifier(query.payment_identifier)
            if found is None:
                return LookupResult([], False, None)
            owner, focus = found
            clauses.append("c.customer_id = ?")
            params.append(owner)
        if query.any_identifier:  # one box that accepts any of the four identifiers: they are alternatives, not a combination
            text = query.any_identifier
            alternatives, values = ["c.bill_identifier = ?", "c.meter_serial = ?"], [text, text]
            if text.isdigit() and len(text) <= 18:
                alternatives.append("c.customer_id = ?")
                values.append(int(text))
            found = self._resolve_payment_identifier(text)
            if found is not None:
                alternatives.append("c.customer_id = ?")
                values.append(found[0])
                focus = found[1]
            clauses.append("(" + " OR ".join(alternatives) + ")")
            params.extend(values)
        for token in query.name_tokens:
            clauses.append(f"{_NORMALIZED_NAME} LIKE ? ESCAPE '\\'")
            params.extend([*_NAME_NORMALIZER_PARAMS, f"%{_escape_like(token)}%"])
        if query.province:
            clauses.append("r.province_fa = ?")
            params.append(query.province)
        if not clauses:
            raise InputError(".حداقل یکی از مشخصات را وارد کنید")
        sql = _CUSTOMER_SELECT + "WHERE " + " AND ".join(clauses) + " ORDER BY c.full_name_fa, c.customer_id"
        rows = self.conn.cursor().execute(sql, tuple(params)).fetchmany(limit + 1)
        customers = [_customer_from_row(r) for r in rows[:limit]]
        return LookupResult(customers, len(rows) > limit, focus if len(customers) == 1 else None)

    def _resolve_payment_identifier(self, identifier: str) -> tuple[int, tuple[int, int]] | None:
        """(customer_id, (year, month)) of the bill with this payment identifier, or None.

        Fast path: in this project's data the identifier is '7' + the 12-digit bill id, and bill_id is the primary key, so the
        bill is found by an index seek (the identifier is then compared, so a coincidence can never give a wrong bill).
        Fallback: a scan of dbo.bills, used only when the identifier does not have that shape."""
        cursor = self.conn.cursor()
        if len(identifier) == 13 and identifier.startswith("7") and identifier[1:].isdigit():
            row = cursor.execute("SELECT customer_id, jalali_year, jalali_month FROM dbo.bills WHERE bill_id = ? AND payment_identifier = ?",
                                 (int(identifier[1:]), identifier)).fetchone()
            if row is not None:
                owner, year, month = tuple(row)
                return int(owner), (int(year), int(month))
        row = cursor.execute("SELECT customer_id, jalali_year, jalali_month FROM dbo.bills WHERE payment_identifier = ?", (identifier,)).fetchone()
        if row is None:
            return None
        owner, year, month = tuple(row)
        return int(owner), (int(year), int(month))

    def sample_ids(self, limit: int = 12) -> list[int]:
        """A few real customer IDs (lowest first) so a demo user has something to type; one indexed range read."""
        cursor = self.conn.cursor().execute("SELECT customer_id FROM dbo.customers ORDER BY customer_id")
        return [int(tuple(row)[0]) for row in cursor.fetchmany(limit)]

    def list_bills(self, customer_id: int) -> list[BillRecord]:
        """All bills of a customer, oldest first."""
        cursor = self.conn.cursor().execute(_BILLS_SQL, (int(customer_id),))
        bills = []
        for row in cursor.fetchall():
            values = dict(zip(BILL_COLUMNS, tuple(row)))
            for name in ("period_start", "period_end", "due_date", "payment_date"):
                values[name] = as_date(values[name])
            for name in BILL_COLUMNS:
                if name not in ("period_start", "period_end", "due_date", "payment_date", "reading_type", "payment_status", "payment_identifier"):
                    values[name] = int(values[name])
            bills.append(BillRecord(**values))
        return bills

    def zone_curve(self, climate_zone: str) -> dict[tuple[int, int], float]:
        """Average 30-day consumption of residential customers in the climate zone, per month (from the Phase 4 results).

        Returns {} when analytics were never run: the chart simply leaves this line out."""
        try:
            rows = self.conn.cursor().execute(
                "SELECT jalali_year, jalali_month, avg_kwh_30d FROM dbo.analytics_zone_monthly WHERE climate_zone = ?", (climate_zone,)
            ).fetchall()
        except Exception:  # noqa: BLE001 - the table may not exist yet; that is not an error for the customer screen
            return {}
        return {(int(y), int(m)): float(_num(v)) for y, m, v in (tuple(r) for r in rows)}

    # ---- derived values
    def summary(self, bills: list[BillRecord]) -> CustomerSummary:
        unpaid = [b for b in bills if b.payment_status == "UNPAID"]
        overdue = [b for b in unpaid if b.due_date < self.as_of]
        total_kwh = sum(b.consumption_kwh for b in bills)
        return CustomerSummary(
            bill_count=len(bills),
            first_period=bills[0].key if bills else None,
            last_period=bills[-1].key if bills else None,
            avg_kwh=total_kwh / len(bills) if bills else 0.0,
            total_kwh=total_kwh,
            total_billed=sum(b.total_amount for b in bills),
            unpaid_count=len(unpaid),
            unpaid_amount=sum(b.payable_amount for b in unpaid),
            overdue_count=len(overdue),
            overdue_amount=sum(b.payable_amount for b in overdue),
        )

    def detail(self, record: BillRecord, customer: CustomerInfo, previous: BillRecord | None = None) -> BillDetail:
        """The bill as printed: tier table plus a check that the stored amounts re-compute from the readings.

        ``previous`` is the bill of the period before (when there is one): it gives the change in consumption."""
        category = self.tariff.category(customer.category_code)
        tiers = tuple(TierRow(t.tier_no, t.from_kwh, t.to_kwh, t.rate_rial, t.kwh_30d, t.amount_30d)
                      for t in billing.split_into_tiers(category, record.normalized_kwh_30))
        mismatches: list[str] = []
        try:
            fresh = billing.calculate_bill(
                self.tariff, customer.category_code, previous_reading=record.previous_reading,
                current_reading=record.current_reading, period_days=record.period_days,
                contract_power_kw=customer.contract_power_kw, previous_credit=record.previous_credit,
            )
            mismatches = [name for name in _RECOMPUTED_FIELDS if getattr(fresh, name) != getattr(record, name)]
            monthly = fresh.monthly_amount_30d
        except (BillingError, KeyError) as exc:
            mismatches = [f"error: {exc}"]
            monthly = sum(t.amount_30d for t in tiers)
        overdue = record.payment_status == "UNPAID" and record.due_date < self.as_of
        change = None
        if previous is not None and previous.normalized_kwh_30 > 0:
            change = (record.normalized_kwh_30 - previous.normalized_kwh_30) * 100.0 / previous.normalized_kwh_30
        late = (record.payment_date - record.due_date).days if record.payment_date and record.payment_date > record.due_date else 0
        return BillDetail(record, tiers, monthly, not mismatches, tuple(mismatches), overdue,
                          (self.as_of - record.due_date).days if overdue else 0,
                          record.consumption_kwh / record.period_days if record.period_days else 0.0, change, late)


# ------------------------------------------------------------------------------------------------ estimator
def estimate_bill(tariff: Tariff, category_code: str, previous: str, current: str, days: str, power_kw: str,
                  credit: str = "0") -> Estimate:
    """Typed values -> a full bill from the same engine that produced the stored bills. Raises InputError (Persian)."""
    prev = parse_positive_int(previous, "قرائت قبلی", 0)
    cur = parse_positive_int(current, "قرائت فعلی", 0)
    period = parse_positive_int(days, "تعداد روز دوره", 1, billing.MAX_PERIOD_DAYS)
    power = parse_positive_int(power_kw, "قدرت قراردادی (کیلووات)", 1)
    credit_value = parse_positive_int(credit or "0", "بستانکاری قبلی", 0)
    if cur < prev:
        raise InputError(".قرائت فعلی نمی‌تواند از قرائت قبلی کمتر باشد")
    try:
        category = tariff.category(category_code)
        bill = billing.calculate_bill(tariff, category_code, previous_reading=prev, current_reading=cur, period_days=period,
                                      contract_power_kw=power, previous_credit=credit_value)
    except (BillingError, KeyError) as exc:
        raise InputError(f":محاسبه ممکن نشد {exc}") from exc
    notes = []
    if period != tariff.days_per_month:
        notes.append(".پلکان‌ها بر مبنای مصرف ۳۰ روزه محاسبه شده‌اند و مبلغ به نسبت روزهای دوره تعدیل می‌شود")
    return Estimate(bill, category.name_fa, notes)


def snapshot_date(settings) -> date:
    """The 'today' of the dataset: from the Parquet manifest, else from config/datagen.toml (same rule as run_analytics.py)."""
    from billing_app.datagen import export
    from billing_app.datagen.params import load_params

    try:
        return date.fromisoformat(export.read_manifest(settings.path("paths.parquet_dir"))["as_of"])
    except (FileNotFoundError, KeyError, ValueError):
        return load_params().as_of


def bill_record_fields() -> tuple[str, ...]:
    return tuple(f.name for f in fields(BillRecord))
