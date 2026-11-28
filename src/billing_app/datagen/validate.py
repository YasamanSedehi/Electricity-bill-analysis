"""Checks a generated dataset against the database rules BEFORE anything is loaded.

``bill_rule_violations`` / ``customer_rule_violations`` re-implement every CHECK, PRIMARY KEY, UNIQUE and FOREIGN
KEY constraint of sql/02_create_tables.sql (using the same constraint names), plus the column sizes and integer
ranges SQL Server would enforce by raising an overflow or truncation error. A dataset with an empty result will
load without constraint errors. ``checksums`` produces the figures that are compared after loading (SQL Server and
Parquet must show exactly the same numbers).
"""
from __future__ import annotations

import numpy as np

from billing_app.datagen.billing_vec import compute_charges, settle
from billing_app.domain.regions import Region
from billing_app.domain.tariff import Tariff

INT_MAX, SMALLINT_MAX, TINYINT_MAX = 2_147_483_647, 32_767, 255
PAYMENT_STATUSES = ("PAID_ON_TIME", "PAID_LATE", "UNPAID", "SETTLED")


def _present(values: np.ndarray) -> np.ndarray:
    """True where an object array holds a value (is not None)."""
    return np.frompyfunc(lambda x: x is not None, 1, 1)(values).astype(bool)


def _longest(values: np.ndarray) -> int:
    return int(np.char.str_len(values.astype(str)).max()) if len(values) else 0


def _count(mask: np.ndarray) -> int:
    return int(np.count_nonzero(mask))


def bill_rule_violations(bills: dict[str, np.ndarray], customer_ids: np.ndarray) -> dict[str, int]:
    """Number of rows breaking each bills-table rule. Empty dict = the data satisfies every rule."""
    b = bills
    start = b["period_start"].astype("datetime64[D]").astype(np.int64)
    end = b["period_end"].astype("datetime64[D]").astype(np.int64)
    due = b["due_date"].astype("datetime64[D]").astype(np.int64)
    has_paid = ~np.isnat(b["payment_date"])
    paid = b["payment_date"].astype("datetime64[D]").astype(np.int64)  # NaT becomes a huge negative number; guarded below
    payable, total, credit = b["payable_amount"], b["total_amount"], b["previous_credit"]
    status = b["payment_status"]
    has_identifier = _present(b["payment_identifier"])
    net = total - credit

    amount_columns = ("consumption_charge", "subscription_fee", "fuel_cost", "vat", "levy", "insurance", "previous_credit")
    bad = {
        "CK_bills_month": ~((b["jalali_month"] >= 1) & (b["jalali_month"] <= 12) & (b["jalali_year"] >= 1300) & (b["jalali_year"] <= 1500)),
        "CK_bills_period": ~((end > start) & (b["period_days"] >= 1) & (b["period_days"] <= 366) & (b["period_days"] == end - start)),
        "CK_bills_reading_type": ~np.isin(b["reading_type"], ("ACTUAL", "ESTIMATED")),
        "CK_bills_readings": ~((b["previous_reading"] >= 0) & (b["current_reading"] >= b["previous_reading"])
                               & (b["consumption_kwh"] == b["current_reading"] - b["previous_reading"])),
        "CK_bills_normalized": b["normalized_kwh_30"] < 0,
        "CK_bills_amounts": np.any([b[c] < 0 for c in amount_columns], axis=0),
        "CK_bills_taxes": b["taxes_and_fees"] != b["subscription_fee"] + b["fuel_cost"] + b["vat"] + b["levy"] + b["insurance"],
        "CK_bills_total": total != b["consumption_charge"] + b["taxes_and_fees"],
        "CK_bills_payable": ~((payable >= 0) & (payable % 1000 == 0) & (payable <= total)),
        "CK_bills_remainder": ~((b["rounding_remainder"] >= 0) & (b["rounding_remainder"] <= 999)),
        "CK_bills_settlement": ~(((net > 0) & (payable + b["rounding_remainder"] == net))
                                 | ((net <= 0) & (payable == 0) & (b["rounding_remainder"] == 0))),
        "CK_bills_status": ~np.isin(status, PAYMENT_STATUSES),
        "CK_bills_payment": ~(((status == "SETTLED") & (payable == 0) & ~has_paid)
                              | ((status == "UNPAID") & (payable > 0) & ~has_paid)
                              | ((status == "PAID_ON_TIME") & (payable > 0) & has_paid & (paid <= due))
                              | ((status == "PAID_LATE") & (payable > 0) & has_paid & (paid > due))),
        "CK_bills_payment_identifier": ~(((payable == 0) & ~has_identifier) | ((payable > 0) & has_identifier)),
        "CK_bills_dates": ~((due >= end) & (~has_paid | (paid >= end))),
        "TYPE_RANGE_bills": (
            (b["previous_reading"] > INT_MAX) | (b["current_reading"] > INT_MAX) | (b["consumption_kwh"] > INT_MAX)
            | (b["normalized_kwh_30"] > INT_MAX) | (b["period_days"] > SMALLINT_MAX) | (b["jalali_year"] > SMALLINT_MAX)
            | (b["jalali_month"] > TINYINT_MAX)
        ),
    }
    result = {name: _count(mask) for name, mask in bad.items() if _count(mask)}

    if np.unique(b["bill_id"]).size != b["bill_id"].size:
        result["PK_bills"] = int(b["bill_id"].size - np.unique(b["bill_id"]).size)
    key = np.stack([b["customer_id"], b["jalali_year"], b["jalali_month"]], axis=1)
    unique_keys = np.unique(key, axis=0).shape[0]
    if unique_keys != key.shape[0]:
        result["UQ_bills_customer_period"] = int(key.shape[0] - unique_keys)
    orphans = _count(~np.isin(b["customer_id"], customer_ids))
    if orphans:
        result["FK_bills_customer"] = orphans
    for column, limit in (("payment_status", 14), ("reading_type", 10)):
        if _longest(b[column]) > limit:
            result[f"LENGTH_bills.{column}"] = 1
    if has_identifier.any() and max(len(x) for x in b["payment_identifier"][has_identifier]) > 13:
        result["LENGTH_bills.payment_identifier"] = 1
    return result


def customer_rule_violations(customers: dict[str, np.ndarray], regions: list[Region], tariff: Tariff) -> dict[str, int]:
    c = customers
    household = c["household_count"]
    has_household = _present(household)
    household_values = np.array([0 if x is None else x for x in household.tolist()], dtype=np.int64)
    bad = {
        "CK_customers_id": ~((c["customer_id"] >= 1_000_000_000) & (c["customer_id"] <= 9_999_999_999)),
        "CK_customers_phase": ~np.isin(c["phase"], (1, 3)),
        "CK_customers_amperage": c["amperage"] <= 0,
        "CK_customers_power": c["contract_power_kw"] <= 0,
        "CK_customers_meter": ~np.isin(c["meter_type"], ("SMART", "DIGITAL", "ANALOG")),
        "CK_customers_household": has_household & (household_values <= 0),
        "FK_customers_region": ~np.isin(c["region_id"], [r.region_id for r in regions]),
        "FK_customers_category": ~np.isin(c["category_code"], tariff.category_codes),
        "TYPE_RANGE_customers": (c["amperage"] > SMALLINT_MAX) | (c["contract_power_kw"] > SMALLINT_MAX) | (has_household & (household_values > TINYINT_MAX)),
    }
    result = {name: _count(mask) for name, mask in bad.items() if _count(mask)}
    for column, constraint in (("customer_id", "PK_customers"), ("bill_identifier", "UQ_customers_bill_identifier")):
        duplicates = c[column].size - np.unique(c[column]).size
        if duplicates:
            result[constraint] = int(duplicates)
    for column, limit in (("full_name_fa", 100), ("address_fa", 250), ("meter_serial", 20), ("bill_identifier", 13)):
        if _longest(c[column]) > limit:
            result[f"LENGTH_customers.{column}"] = 1
    return result


def recompute_mismatches(tariff: Tariff, bills: dict[str, np.ndarray], customers: dict[str, np.ndarray]) -> dict[str, int]:
    """Recompute every charge from the readings with the vectorised engine; count rows that differ from the stored ones."""
    ids = customers["customer_id"]
    if np.any(ids[1:] < ids[:-1]):
        raise ValueError("recompute_mismatches needs customers sorted by customer_id")
    row = np.searchsorted(ids, bills["customer_id"])
    charges = compute_charges(
        tariff, customers["category_code"][row], bills["consumption_kwh"], bills["period_days"],
        customers["contract_power_kw"][row].astype(np.int64),
    )
    settlement = settle(tariff, charges["total_amount"], bills["previous_credit"])
    mismatches = {}
    for name, expected in {**charges, **settlement}.items():
        if name in bills:
            differing = _count(bills[name] != expected)
            if differing:
                mismatches[name] = differing
    return mismatches


def checksums(bills: dict[str, np.ndarray], customers: dict[str, np.ndarray]) -> dict:
    """Figures that must be identical in memory, in Parquet and in SQL Server after loading."""
    status, counts = np.unique(bills["payment_status"], return_counts=True)
    return {
        "customers": int(customers["customer_id"].size),
        "bills": int(bills["bill_id"].size),
        "sum_customer_id": int(customers["customer_id"].sum()),
        "sum_consumption_kwh": int(bills["consumption_kwh"].sum()),
        "sum_consumption_charge": int(bills["consumption_charge"].sum()),
        "sum_total_amount": int(bills["total_amount"].sum()),
        "sum_payable_amount": int(bills["payable_amount"].sum()),
        "sum_previous_credit": int(bills["previous_credit"].sum()),
        "status_counts": {str(s): int(n) for s, n in zip(status, counts)},
    }
