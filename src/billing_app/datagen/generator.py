"""Generates the complete synthetic dataset: customers and their monthly bills.

Everything is vectorised NumPy and driven by one seed. The seed is split into independent random streams (customers,
text, calendar, consumption, payments, misc), so changing one part of the model does not reshuffle the others.

Returned arrays are keyed and ordered exactly like the SQL tables (``CUSTOMER_COLUMNS`` / ``BILL_COLUMNS``);
columns that exist only in the Parquet files (ground-truth labels) are kept apart in ``*_extras``.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from billing_app.datagen import billing_vec, calendar, consumption, names_fa, payments
from billing_app.datagen.customers import generate_customers
from billing_app.datagen.params import METER_TYPES, DataGenParams
from billing_app.db.rows import BILL_COLUMNS
from billing_app.domain.regions import Region
from billing_app.domain.tariff import Tariff

Progress = Callable[[str], None]


@dataclass
class Dataset:
    params: DataGenParams
    regions: list[Region]
    tariff: Tariff
    customers: dict[str, np.ndarray]
    bills: dict[str, np.ndarray]
    customer_extras: dict[str, np.ndarray]  # Parquet only: payment_profile, prepaid
    bill_extras: dict[str, np.ndarray]  # Parquet only: anomaly_type (None = normal)
    name_source: str
    timings: dict[str, float] = field(default_factory=dict)

    @property
    def customer_count(self) -> int:
        return int(self.customers["customer_id"].shape[0])

    @property
    def bill_count(self) -> int:
        return int(self.bills["bill_id"].shape[0])


def generate_dataset(params: DataGenParams, regions: list[Region], tariff: Tariff, progress: Progress | None = None) -> Dataset:
    say = progress or (lambda message: None)
    timings: dict[str, float] = {}
    clock = time.perf_counter()

    def lap(stage: str) -> None:
        nonlocal clock
        now = time.perf_counter()
        timings[stage] = now - clock
        say(f"{stage} ({timings[stage]:.1f}s)")
        clock = now

    streams = [np.random.default_rng(s) for s in np.random.SeedSequence(params.seed).spawn(6)]
    r_customers, r_text, r_calendar, r_consumption, r_payment, r_misc = streams

    pools = names_fa.build_name_pools(params.seed, params.use_faker)
    customers = generate_customers(params, regions, tariff, r_customers, r_text, pools)
    lap(f"customers: {params.customers:,} generated (names from {pools.source})")

    n, m = params.customers, params.months
    months = calendar.billing_months(params.end_year, params.end_month, m)
    ordinals = calendar.reading_ordinals(params, customers.latent["reading_day"], r_calendar)
    period_start, period_end = ordinals[:, :-1], ordinals[:, 1:]
    days = period_end - period_start
    lap(f"calendar: {m} billing months, reading dates")

    kwh, anomaly_code = consumption.generate_consumption(
        params, customers.latent["category_index"], customers.latent["zone"], customers.latent["base_kwh_30d"],
        [month for _, month in months], days, r_consumption,
    )
    age_months = np.clip((ordinals[:, 0] - customers.latent["install_ordinal"]) / 30.4, 1, 120)
    opening = np.rint(customers.latent["base_kwh_30d"] * age_months * r_consumption.uniform(0.5, 1.0, size=n)).astype(np.int64)
    current = opening[:, None] + np.cumsum(kwh, axis=1)
    previous = current - kwh
    lap("consumption and meter readings")

    # ---- flatten (customer-major, so rows are in clustered-index order)
    def flat(matrix: np.ndarray) -> np.ndarray:
        return matrix.reshape(-1)

    def per_customer(values: np.ndarray) -> np.ndarray:
        return np.repeat(values, m)

    table = customers.table
    category = per_customer(table["category_code"])
    consumption_flat, days_flat = flat(kwh), flat(days)
    charges = billing_vec.compute_charges(tariff, category, consumption_flat, days_flat, per_customer(table["contract_power_kw"]))
    credit = payments.prepaid_credit(charges["total_amount"], per_customer(customers.latent["prepaid"]), r_payment)
    settlement = billing_vec.settle(tariff, charges["total_amount"], credit)
    lap("billing: charges and settlement")

    end_flat = flat(period_end)
    due_flat = end_flat + tariff.due_days_after_reading
    paid = payments.simulate_payment_dates(
        params, tariff, settlement["payable_amount"], end_flat, due_flat,
        per_customer(customers.latent["payment_profile_index"]), r_payment,
    )
    status = payments.payment_status(settlement["payable_amount"], paid, due_flat)
    lap("payments")

    bill_count = n * m
    bill_id = np.arange(1, bill_count + 1, dtype=np.int64)
    payment_identifier = np.full(bill_count, None, dtype=object)
    payable_rows = np.flatnonzero(settlement["payable_amount"] > 0)
    payment_identifier[payable_rows] = [f"7{b:012d}" for b in bill_id[payable_rows].tolist()]

    meter_index = np.zeros(n, dtype=np.int64)
    for i, name in enumerate(METER_TYPES):
        meter_index[table["meter_type"] == name] = i
    estimated_p = np.array([params.meters[name].estimated_probability for name in METER_TYPES])[meter_index]
    estimated = r_misc.random((n, m)) < estimated_p[:, None]

    year_of = np.array([y for y, _ in months], dtype=np.int64)
    month_of = np.array([mo for _, mo in months], dtype=np.int64)
    bills = {
        "bill_id": bill_id,
        "customer_id": per_customer(table["customer_id"]),
        "jalali_year": np.tile(year_of, n),
        "jalali_month": np.tile(month_of, n),
        "period_start": calendar.ordinals_to_dates(flat(period_start)),
        "period_end": calendar.ordinals_to_dates(end_flat),
        "period_days": days_flat,
        "reading_type": np.where(flat(estimated), "ESTIMATED", "ACTUAL"),
        "previous_reading": flat(previous),
        "current_reading": flat(current),
        "consumption_kwh": consumption_flat,
        "normalized_kwh_30": charges["normalized_kwh_30"],
        "consumption_charge": charges["consumption_charge"],
        "subscription_fee": charges["subscription_fee"],
        "fuel_cost": charges["fuel_cost"],
        "vat": charges["vat"],
        "levy": charges["levy"],
        "insurance": charges["insurance"],
        "taxes_and_fees": charges["taxes_and_fees"],
        "total_amount": charges["total_amount"],
        "previous_credit": credit,
        "payable_amount": settlement["payable_amount"],
        "rounding_remainder": settlement["rounding_remainder"],
        "payment_status": status,
        "payment_identifier": payment_identifier,
        "due_date": calendar.ordinals_to_dates(due_flat),
        "payment_date": np.where(paid >= 0, calendar.ordinals_to_dates(np.maximum(paid, calendar.EPOCH_ORDINAL)), np.datetime64("NaT", "D")),
    }
    assert tuple(bills) == BILL_COLUMNS, "generate_dataset() is out of sync with BILL_COLUMNS"

    names = np.array(consumption.ANOMALY_NAMES, dtype=object)
    extras = {"anomaly_type": names[flat(anomaly_code)]}
    customer_extras = {
        "payment_profile": customers.latent["payment_profile"],
        "prepaid": customers.latent["prepaid"],
    }
    lap(f"assembled {bill_count:,} bills")

    return Dataset(params, regions, tariff, table, bills, customer_extras, extras, customers.name_source, timings)
