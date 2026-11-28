"""The billing engine: one pure function that turns two meter readings into a complete bill.

Rules (all verified against the sample bill: tariff 11010, readings 858 -> 1092 over 27 days):

 1. consumption_kwh   = current reading - previous reading                      234
 2. normalized_kwh    = consumption x 30 / period_days  (rounded half up)       260
 3. monthly amount    = sum over tiers of (kWh falling in the tier) x rate
                        = 200 x 5,170 + 60 x 19,884                       2,227,040
 4. consumption_charge = monthly amount x period_days / 30 (half up)        2,004,336
 5. subscription      = contract kW x rate x period_days / 30   (calibrated)    14,857
 6. fuel_cost         = consumption_kwh x rate per kWh           (calibrated)    75,239
 7. vat               = 10 % of (consumption charge + subscription + fuel)      209,443
 8. levy              = 10 % of (consumption charge + fuel)                     207,957
 9. insurance         = rate per day x period_days                (calibrated)     5,400
10. total_amount      = sum of 4 to 9                                         2,517,232
11. net = total - previous credit; the payable amount is net rounded DOWN to a multiple
    of 1,000 rial; the leftover (0-999) is the "rounding remainder" (کسر هزار ریال),
    632 on the sample bill. If the credit exceeds the total, nothing is payable and the
    unused credit is carried forward.

Rounding: items 2, 4, 5 and 6 round half up; taxes (7, 8) round down. Taxes round down
because the levy on the sample bill is 207,957.5 before rounding and is printed as 207,957.
All inputs and outputs are integers (rial), so results are exact and reproducible.

Simplification: real bills split a period at the date a tariff changes (the sample carries
a footnote about 1405/08/01). The synthetic data uses one tariff for every month.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, timedelta

from billing_app.domain.tariff import CategoryTariff, Tariff

MAX_PERIOD_DAYS = 366
PAYMENT_STATUSES = ("PAID_ON_TIME", "PAID_LATE", "UNPAID", "SETTLED")
READING_TYPES = ("ACTUAL", "ESTIMATED")


class BillingError(ValueError):
    """Invalid billing input (negative consumption, impossible period, ...)."""


def round_div(numerator: int, denominator: int) -> int:
    """numerator / denominator rounded half up, for non-negative integers (exact, no floats)."""
    if denominator <= 0 or numerator < 0:
        raise BillingError(f"round_div needs numerator >= 0 and denominator > 0, got {numerator}/{denominator}")
    return (2 * numerator + denominator) // (2 * denominator)


@dataclass(frozen=True, slots=True)
class TierLine:
    """One row of the tier table printed on the bill (all figures per 30 days)."""

    tier_no: int
    from_kwh: int
    to_kwh: int | None
    rate_rial: int
    kwh_30d: int
    amount_30d: int


@dataclass(frozen=True, slots=True)
class Bill:
    category_code: str
    previous_reading: int
    current_reading: int
    consumption_kwh: int
    period_days: int
    normalized_kwh_30: int
    tier_lines: tuple[TierLine, ...]
    monthly_amount_30d: int
    consumption_charge: int
    subscription_fee: int
    fuel_cost: int
    vat: int
    levy: int
    insurance: int
    taxes_and_fees: int  # subscription + fuel + vat + levy + insurance
    total_amount: int  # consumption_charge + taxes_and_fees   ("جمع دوره")
    previous_credit: int
    payable_amount: int  # multiple of 1,000 rial
    rounding_remainder: int  # "کسر هزار ریال", 0-999
    new_credit: int  # unused credit carried forward

    def to_dict(self) -> dict:
        return asdict(self)


def split_into_tiers(category: CategoryTariff, normalized_kwh: int) -> tuple[TierLine, ...]:
    """Distribute the 30-day consumption over the tariff's tiers."""
    lines = []
    for number, tier in enumerate(category.tiers, start=1):
        upper = normalized_kwh if tier.to_kwh is None else min(normalized_kwh, tier.to_kwh)
        kwh = max(0, upper - tier.from_kwh)
        lines.append(TierLine(number, tier.from_kwh, tier.to_kwh, tier.rate_rial, kwh, kwh * tier.rate_rial))
    return tuple(lines)


def calculate_bill(
    tariff: Tariff,
    category_code: str,
    *,
    previous_reading: int,
    current_reading: int,
    period_days: int,
    contract_power_kw: int,
    previous_credit: int = 0,
) -> Bill:
    for name, value in (
        ("previous_reading", previous_reading),
        ("current_reading", current_reading),
        ("period_days", period_days),
        ("contract_power_kw", contract_power_kw),
        ("previous_credit", previous_credit),
    ):
        if isinstance(value, bool) or not isinstance(value, int):
            raise BillingError(f"{name} must be an integer, got {value!r}")
    if previous_reading < 0:
        raise BillingError("previous_reading must not be negative")
    if current_reading < previous_reading:
        raise BillingError(f"current reading {current_reading} is below the previous reading {previous_reading}")
    if not 1 <= period_days <= MAX_PERIOD_DAYS:
        raise BillingError(f"period_days must be between 1 and {MAX_PERIOD_DAYS}, got {period_days}")
    if contract_power_kw < 1:
        raise BillingError("contract_power_kw must be at least 1")
    if previous_credit < 0:
        raise BillingError("previous_credit must not be negative")

    category = tariff.category(category_code)
    fees = category.fees
    days_per_month = tariff.days_per_month

    consumption = current_reading - previous_reading
    normalized = round_div(consumption * days_per_month, period_days)
    tier_lines = split_into_tiers(category, normalized)
    monthly_amount = sum(line.amount_30d for line in tier_lines)

    consumption_charge = round_div(monthly_amount * period_days, days_per_month)
    subscription = round_div(
        contract_power_kw * fees.subscription_deci_rial_per_kw_30d * period_days, 10 * days_per_month
    )
    fuel = round_div(consumption * fees.fuel_milli_rial_per_kwh, 1000)
    vat = (consumption_charge + subscription + fuel) * fees.vat_bp // 10_000
    levy = (consumption_charge + fuel) * fees.levy_bp // 10_000
    insurance = fees.insurance_rial_per_day * period_days

    taxes_and_fees = subscription + fuel + vat + levy + insurance
    total = consumption_charge + taxes_and_fees

    net = total - previous_credit
    if net > 0:
        payable = net // tariff.payable_rounding_rial * tariff.payable_rounding_rial
        remainder = net - payable
        new_credit = 0
    else:
        payable, remainder, new_credit = 0, 0, -net

    return Bill(
        category_code=category_code,
        previous_reading=previous_reading,
        current_reading=current_reading,
        consumption_kwh=consumption,
        period_days=period_days,
        normalized_kwh_30=normalized,
        tier_lines=tier_lines,
        monthly_amount_30d=monthly_amount,
        consumption_charge=consumption_charge,
        subscription_fee=subscription,
        fuel_cost=fuel,
        vat=vat,
        levy=levy,
        insurance=insurance,
        taxes_and_fees=taxes_and_fees,
        total_amount=total,
        previous_credit=previous_credit,
        payable_amount=payable,
        rounding_remainder=remainder,
        new_credit=new_credit,
    )


def payment_status(payable_amount: int, due: date, payment_date: date | None) -> str:
    """Status of a bill given what is payable and when (if ever) it was paid.

    SETTLED      nothing to pay (credit covered the bill; sample bill: payable 0, shown as "paid")
    UNPAID       something is payable and no payment has been made
    PAID_ON_TIME paid on or before the due date
    PAID_LATE    paid after the due date
    """
    if payable_amount < 0:
        raise BillingError("payable_amount must not be negative")
    if payable_amount == 0:
        if payment_date is not None:
            raise BillingError("a bill with nothing payable cannot have a payment date")
        return "SETTLED"
    if payment_date is None:
        return "UNPAID"
    return "PAID_ON_TIME" if payment_date <= due else "PAID_LATE"


def due_date(tariff: Tariff, period_end: date) -> date:
    """Payment deadline: a fixed number of days after the reading (11 on the sample bill)."""
    return period_end + timedelta(days=tariff.due_days_after_reading)
