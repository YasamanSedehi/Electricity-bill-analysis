"""Simulates who pays what and when.

* Prepaid customers carry a credit that covers (almost) the whole bill, like the sample bill
  (credit 2,516,600 against a total of 2,517,232, leaving a remainder of 632 that is not payable).
* Every other customer has a payment profile (punctual / occasional / delinquent) that decides whether each bill is
  paid on time, paid late or left unpaid.
* A payment dated after the snapshot date ("as of") has not happened yet, so that bill is still UNPAID. This is why
  the most recent bills are mostly unpaid, as in real life.
"""
from __future__ import annotations

import numpy as np

from billing_app.datagen.params import PROFILE_ORDER, DataGenParams
from billing_app.domain.tariff import Tariff

NO_PAYMENT = -1
STATUS_NAMES = ("SETTLED", "UNPAID", "PAID_ON_TIME", "PAID_LATE")


def prepaid_credit(total: np.ndarray, prepaid: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Credit applied to each bill: for prepaid customers the total minus a small leftover, rounded down to 100 rial."""
    leftover = rng.integers(0, 1000, size=total.shape[0])
    return np.where(prepaid, np.maximum(0, (total - leftover) // 100 * 100), 0)


def simulate_payment_dates(
    params: DataGenParams,
    tariff: Tariff,
    payable: np.ndarray,
    period_end: np.ndarray,
    due: np.ndarray,
    profile_index: np.ndarray,
    rng: np.random.Generator,
) -> np.ndarray:
    """Payment date as a Gregorian ordinal per bill, or NO_PAYMENT (-1) when nothing was paid (yet)."""
    size = payable.shape[0]
    on_time_p = np.array([params.payment_profiles[p].on_time for p in PROFILE_ORDER])[profile_index]
    late_p = np.array([params.payment_profiles[p].late for p in PROFILE_ORDER])[profile_index]

    draw = rng.random(size)
    pays_on_time = draw < on_time_p
    pays_late = (draw >= on_time_p) & (draw < on_time_p + late_p)

    offset = 1 + np.rint(rng.gamma(params.on_time_gamma_shape, params.on_time_gamma_scale, size)).astype(np.int64)
    on_time_date = period_end + np.minimum(offset, tariff.due_days_after_reading)  # 1 .. due_days after the reading
    late_delay = np.minimum(rng.geometric(params.late_geometric_p, size), params.late_max_days)
    late_date = due + late_delay  # at least one day after the due date

    paid = np.where(pays_on_time, on_time_date, np.where(pays_late, late_date, NO_PAYMENT))
    paid = np.where(paid > params.as_of.toordinal(), NO_PAYMENT, paid)  # has not happened yet
    return np.where(payable == 0, NO_PAYMENT, paid)


def payment_status(payable: np.ndarray, paid: np.ndarray, due: np.ndarray) -> np.ndarray:
    """SETTLED / UNPAID / PAID_ON_TIME / PAID_LATE per bill (same rule as ``billing.payment_status``)."""
    conditions = [payable == 0, paid == NO_PAYMENT, paid <= due]
    return np.select(conditions, ["SETTLED", "UNPAID", "PAID_ON_TIME"], default="PAID_LATE")
