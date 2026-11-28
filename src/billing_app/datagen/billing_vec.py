"""Vectorised billing: the same integer arithmetic as ``domain.billing.calculate_bill``, over whole arrays.

Computing 1.2 million bills with the scalar engine would take minutes; this version takes a second or two. It is
only trustworthy because ``tests/test_datagen.py`` checks it against the scalar engine on every row of a generated
dataset (and the scalar engine is in turn checked against the real sample bill).
"""
from __future__ import annotations

import numpy as np

from billing_app.domain.tariff import Tariff


def round_div(numerator, denominator):
    """Half-up integer division, elementwise (numerator >= 0, denominator > 0)."""
    return (2 * numerator + denominator) // (2 * denominator)


def compute_charges(
    tariff: Tariff,
    category: np.ndarray,
    consumption_kwh: np.ndarray,
    period_days: np.ndarray,
    power_kw: np.ndarray,
) -> dict[str, np.ndarray]:
    """All charge columns for 1-D arrays of bills (one entry per bill)."""
    size = consumption_kwh.shape[0]
    names = ("normalized_kwh_30", "consumption_charge", "subscription_fee", "fuel_cost", "vat", "levy", "insurance")
    out = {name: np.zeros(size, dtype=np.int64) for name in names}
    dpm = tariff.days_per_month

    for code in tariff.category_codes:
        rows = np.flatnonzero(category == code)
        if rows.size == 0:
            continue
        cat = tariff.category(code)
        fees = cat.fees
        c, d, p = consumption_kwh[rows], period_days[rows], power_kw[rows]

        normalized = round_div(c * dpm, d)
        monthly = np.zeros(rows.size, dtype=np.int64)
        for tier in cat.tiers:
            upper = normalized if tier.to_kwh is None else np.minimum(normalized, tier.to_kwh)
            monthly += np.maximum(0, upper - tier.from_kwh) * tier.rate_rial

        charge = round_div(monthly * d, dpm)
        subscription = round_div(p * fees.subscription_deci_rial_per_kw_30d * d, 10 * dpm)
        fuel = round_div(c * fees.fuel_milli_rial_per_kwh, 1000)
        out["normalized_kwh_30"][rows] = normalized
        out["consumption_charge"][rows] = charge
        out["subscription_fee"][rows] = subscription
        out["fuel_cost"][rows] = fuel
        out["vat"][rows] = (charge + subscription + fuel) * fees.vat_bp // 10_000
        out["levy"][rows] = (charge + fuel) * fees.levy_bp // 10_000
        out["insurance"][rows] = fees.insurance_rial_per_day * d

    out["taxes_and_fees"] = out["subscription_fee"] + out["fuel_cost"] + out["vat"] + out["levy"] + out["insurance"]
    out["total_amount"] = out["consumption_charge"] + out["taxes_and_fees"]
    return out


def settle(tariff: Tariff, total: np.ndarray, credit: np.ndarray) -> dict[str, np.ndarray]:
    """Payable amount (rounded down to the rounding unit), remainder and unused credit."""
    net = total - credit
    unit = tariff.payable_rounding_rial
    positive = net > 0
    payable = np.where(positive, net // unit * unit, 0)
    return {
        "payable_amount": payable,
        "rounding_remainder": np.where(positive, net - payable, 0),
        "new_credit": np.where(positive, 0, -net),
    }
