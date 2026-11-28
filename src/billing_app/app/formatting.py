"""Everything that turns a number, a date or a code into the text the user reads.

Two rules from Phase 1 are applied here, in one place:
* digits are Persian (``ui.persian_digits = true`` in settings.toml; set it to false for Latin digits), and
* units are Persian words, never "kWh" / "Rial", because an English word inside a Persian sentence is the one thing
  Tk on Windows lays out wrongly (see gui/rtl.py).
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from billing_app.domain import jalali
from billing_app.gui import rtl

THOUSANDS_FA = "\u066c"  # ٬  
DECIMAL_FA = "\u066b"  # ٫  
PERCENT_FA = "\u066a"  # ٪
RIAL = "ریال"
UNIT_KWH = rtl.UNIT_KWH
DASH = "-"

_persian = True


def configure(settings) -> None:
    """Read ``ui.persian_digits`` (default true)."""
    global _persian
    _persian = bool(settings.get("ui.persian_digits", True))


def set_persian_digits(enabled: bool) -> None:
    global _persian
    _persian = bool(enabled)


def persian_digits_enabled() -> bool:
    return _persian


def digits(text) -> str:
    """Persian digits when enabled, otherwise the text unchanged."""
    return rtl.to_persian_digits(str(text)) if _persian else str(text)


def _plain(value):
    return float(value) if isinstance(value, Decimal) else value


def number(value, decimals: int = 0) -> str:
    """1234567.8 -> '۱٬۲۳۴٬۵۶۸' (grouped thousands). None -> '—'."""
    if value is None:
        return DASH
    value = _plain(value)
    text = f"{value:,.{decimals}f}"
    if _persian:
        text = text.replace(",", "\x00").replace(".", DECIMAL_FA).replace("\x00", THOUSANDS_FA)
        return rtl.to_persian_digits(text)
    return text


def plain_int(value) -> str:
    """No grouping: for identifiers such as the customer ID or the bill identifier."""
    return digits(int(value)) if value is not None else DASH


def rial(value) -> str:
    return DASH if value is None else f"{number(value)} {RIAL}"


def kwh(value, decimals: int = 0) -> str:
    return DASH if value is None else f"{number(value, decimals)} {UNIT_KWH}"


def percent(value, decimals: int = 1) -> str:
    if value is None:
        return DASH
    return f"{number(value, decimals)}{PERCENT_FA if _persian else '%'}"


def compact_rial(value) -> str:
    """Large amounts for dashboard cards: millions or billions of rial (1 billion = 1,000,000,000)."""
    if value is None:
        return DASH
    value = float(_plain(value))
    if abs(value) >= 1e9:
        return f"{number(value / 1e9, 1 if abs(value) < 1e11 else 0)} میلیارد {RIAL}"
    if abs(value) >= 1e6:
        return f"{number(value / 1e6, 1 if abs(value) < 1e8 else 0)} میلیون {RIAL}"
    return rial(value)


def compact_count(value) -> str:
    """12345678 -> '۱۲٫۳ میلیون', 98765 -> '۹۸٬۷۶۵'."""
    if value is None:
        return DASH
    value = float(_plain(value))
    if abs(value) >= 1e6:
        return f"{number(value / 1e6, 1)} میلیون"
    return number(value)


def jalali_date(value: date | datetime | None) -> str:
    if value is None:
        return DASH
    if isinstance(value, datetime):
        value = value.date()
    return digits(str(jalali.from_gregorian(value)))


def month_label(year: int, month: int) -> str:
    """'آبان ۱۴۰۵'"""
    return f"{jalali.MONTH_NAMES_FA[int(month) - 1]} {digits(int(year))}"


def month_short(month: int) -> str:
    return jalali.MONTH_NAMES_FA[int(month) - 1]


def year_month(year: int, month: int) -> str:
    """'۱۴۰۵/۰۸'"""
    return digits(f"{int(year):04d}/{int(month):02d}")


def seconds(value) -> str:
    if value is None:
        return DASH
    value = float(_plain(value))
    return f"{number(value * 1000)} میلی‌ثانیه" if value < 1 else f"{number(value, 1)} ثانیه"


def datetime_text(value) -> str:
    if value is None:
        return DASH
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return f"{jalali_date(value)} {digits(value.strftime('%H:%M'))}"


# ------------------------------------------------------------------------------------------------ names of codes
STATUS_FA = {
    "PAID_ON_TIME": "پرداخت به‌موقع",
    "PAID_LATE": "پرداخت با تأخیر",
    "UNPAID": "پرداخت‌نشده",
    "SETTLED": "تسویه‌شده",
}
CLIMATE_FA = {
    "COLD": "سرد",
    "TEMPERATE": "معتدل",
    "MODERATE_HUMID": "معتدل و مرطوب",
    "HOT_DRY": "گرم و خشک",
    "HOT_HUMID": "گرم و مرطوب",
}
METER_FA = {"SMART": "هوشمند", "DIGITAL": "دیجیتال", "ANALOG": "آنالوگ"}
READING_FA = {"ACTUAL": "واقعی", "ESTIMATED": "برآوردی"}
CATEGORY_FA = {  # fallback; the real names come from dbo.tariff_categories when available
    "RESIDENTIAL": "خانگی", "COMMERCIAL": "تجاری", "INDUSTRIAL": "صنعتی", "AGRICULTURAL": "کشاورزی", "PUBLIC": "عمومی و اداری",
}
RULE_FA = {
    "ZERO": "مصرف صفر",
    "SPIKE": "جهش ناگهانی",
    "LEVEL_UP": "افزایش پایدار",
    "LEVEL_DOWN": "کاهش پایدار",
}
INJECTED_FA = {
    "SPIKE": "جهش ناگهانی",
    "ZERO": "مصرف صفر",
    "SUSTAINED_HIGH": "افزایش پایدار",
    "SUSTAINED_DROP": "کاهش پایدار",
}
AGING_FA = {
    "Not yet due": "سررسید نشده",
    "1-30 days": "۱ تا ۳۰ روز",
    "31-60 days": "۳۱ تا ۶۰ روز",
    "61-90 days": "۶۱ تا ۹۰ روز",
    "Over 90 days": "بیش از ۹۰ روز",
}
KPI_FA = {
    "total_customers": ("تعداد مشترکان", "count"),
    "total_bills": ("تعداد قبض‌ها", "count"),
    "total_consumption_kwh": ("کل مصرف", "kwh"),
    "avg_consumption_kwh_per_bill": ("میانگین مصرف هر قبض", "kwh"),
    "avg_residential_kwh_30d": ("میانگین مصرف خانگی (۳۰ روزه)", "kwh"),
    "total_revenue_billed": ("درآمد صادرشده", "rial"),
    "total_payable": ("جمع مبلغ قابل پرداخت", "rial"),
    "amount_collected": ("وصول‌شده", "rial"),
    "amount_unpaid": ("وصول‌نشده", "rial"),
    "amount_overdue": ("معوق (سررسید گذشته)", "rial"),
    "overdue_bills": ("تعداد قبض‌های معوق", "count"),
    "collection_rate_pct": ("نرخ وصول", "percent"),
    "late_payment_rate_pct": ("نرخ تأخیر در پرداخت", "percent"),
    "residential_over_pattern_pct": ("خانگی‌های بالاتر از الگو", "percent"),
    "anomaly_bills_flagged": ("قبض‌های غیرعادی", "count"),
    "anomaly_customers_flagged": ("مشترکان غیرعادی", "count"),
}


def status_fa(code: str) -> str:
    return STATUS_FA.get(code, code)


def climate_fa(code: str) -> str:
    return CLIMATE_FA.get(code, code)


def category_fa(code: str, names: dict[str, str] | None = None) -> str:
    return (names or {}).get(code) or CATEGORY_FA.get(code, code)


def kpi_text(key: str, value: float, unit: str) -> str:
    """The value of a KPI in the unit it declares (unit comes from the analytics table, so it cannot drift)."""
    if unit == "percent":
        return percent(value)
    if unit == "rial":
        return compact_rial(value)
    if unit == "kWh":
        return kwh(value) if abs(value) < 1e9 else f"{number(value / 1e9, 2)} میلیارد {UNIT_KWH}"
    return compact_count(value)
