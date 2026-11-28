"""Column order of the bills / customers tables and helpers that build insert rows.

The column tuples below are checked against sql/02_create_tables.sql by a unit test, so the loader
(Phase 3) and the schema can never drift apart silently.
"""
from __future__ import annotations

from datetime import date

from billing_app.domain.billing import Bill

CUSTOMER_COLUMNS = (
    "customer_id", "full_name_fa", "address_fa", "region_id", "category_code", "bill_identifier",
    "phase", "amperage", "contract_power_kw", "meter_type", "meter_serial", "install_date", "household_count",
)

BILL_COLUMNS = (
    "bill_id", "customer_id", "jalali_year", "jalali_month", "period_start", "period_end", "period_days",
    "reading_type", "previous_reading", "current_reading", "consumption_kwh", "normalized_kwh_30",
    "consumption_charge", "subscription_fee", "fuel_cost", "vat", "levy", "insurance", "taxes_and_fees",
    "total_amount", "previous_credit", "payable_amount", "rounding_remainder", "payment_status",
    "payment_identifier", "due_date", "payment_date",
)


def insert_statement(table: str, columns: tuple[str, ...]) -> str:
    """Build a SQL Server INSERT with safely quoted identifiers."""
    quoted_columns = ", ".join(f"[{column}]" for column in columns)
    placeholders = ", ".join("?" for _ in columns)

    return (
        f"INSERT INTO dbo.[{table}] "
        f"({quoted_columns}) VALUES ({placeholders})"
    )



def bill_row(
    bill: Bill,
    *,
    bill_id: int,
    customer_id: int,
    jalali_year: int,
    jalali_month: int,
    period_start: date,
    period_end: date,
    reading_type: str,
    payment_status: str,
    payment_identifier: str | None,
    due_date: date,
    payment_date: date | None,
) -> dict:
    """Merge a calculated Bill with its identifiers and dates into one dict keyed by column name."""
    row = {
        "bill_id": bill_id,
        "customer_id": customer_id,
        "jalali_year": jalali_year,
        "jalali_month": jalali_month,
        "period_start": period_start,
        "period_end": period_end,
        "period_days": bill.period_days,
        "reading_type": reading_type,
        "previous_reading": bill.previous_reading,
        "current_reading": bill.current_reading,
        "consumption_kwh": bill.consumption_kwh,
        "normalized_kwh_30": bill.normalized_kwh_30,
        "consumption_charge": bill.consumption_charge,
        "subscription_fee": bill.subscription_fee,
        "fuel_cost": bill.fuel_cost,
        "vat": bill.vat,
        "levy": bill.levy,
        "insurance": bill.insurance,
        "taxes_and_fees": bill.taxes_and_fees,
        "total_amount": bill.total_amount,
        "previous_credit": bill.previous_credit,
        "payable_amount": bill.payable_amount,
        "rounding_remainder": bill.rounding_remainder,
        "payment_status": payment_status,
        "payment_identifier": payment_identifier,
        "due_date": due_date,
        "payment_date": payment_date,
    }
    assert tuple(row) == BILL_COLUMNS, "bill_row() is out of sync with BILL_COLUMNS"
    return row


def as_params(row: dict, columns: tuple[str, ...]) -> tuple:
    return tuple(row[column] for column in columns)
