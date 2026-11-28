"""Writes the dataset as Parquet files (the analytics copy that Spark reads) plus a manifest of checksums.

Layout under ``data/parquet/``::

    regions/regions.parquet
    tariff_tiers/tariff_tiers.parquet
    customers/customers.parquet
    bills/jalali_year=1404/jalali_month=9/*.parquet      <- partitioned: Spark reads only the months a query needs
    ...

Column types are declared once in ``*_SPEC`` (Arrow type names), so every Parquet file has the same explicit schema.
Amounts and readings are 64-bit, small counters 32-bit, dates are real ``date32`` values, and the ground-truth
labels (``anomaly_type``, ``payment_profile``, ``prepaid``) exist only here, not in SQL Server.
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

import numpy as np

from billing_app.datagen.validate import checksums
from billing_app.db.rows import BILL_COLUMNS, CUSTOMER_COLUMNS

CUSTOMER_SPEC = {
    "customer_id": "int64", "full_name_fa": "string", "address_fa": "string", "region_id": "int32",
    "category_code": "string", "bill_identifier": "string", "phase": "int32", "amperage": "int32",
    "contract_power_kw": "int32", "meter_type": "string", "meter_serial": "string", "install_date": "date32",
    "household_count": "int32",
}
CUSTOMER_EXTRA_SPEC = {"payment_profile": "string", "prepaid": "bool"}

BILL_SPEC = {
    "bill_id": "int64", "customer_id": "int64", "jalali_year": "int32", "jalali_month": "int32",
    "period_start": "date32", "period_end": "date32", "period_days": "int32", "reading_type": "string",
    "previous_reading": "int64", "current_reading": "int64", "consumption_kwh": "int64", "normalized_kwh_30": "int64",
    "consumption_charge": "int64", "subscription_fee": "int64", "fuel_cost": "int64", "vat": "int64", "levy": "int64",
    "insurance": "int64", "taxes_and_fees": "int64", "total_amount": "int64", "previous_credit": "int64",
    "payable_amount": "int64", "rounding_remainder": "int32", "payment_status": "string",
    "payment_identifier": "string", "due_date": "date32", "payment_date": "date32",
}
BILL_EXTRA_SPEC = {"anomaly_type": "string"}

REGION_SPEC = {
    "region_id": "int32", "province_fa": "string", "city_fa": "string", "area_fa": "string",
    "distribution_company_fa": "string", "climate_zone": "string", "consumption_pattern_kwh": "int32",
}
TIER_SPEC = {
    "category_code": "string", "tier_no": "int32", "from_kwh": "int32", "to_kwh": "int32", "rate_rial": "int32",
    "source": "string",
}

PARTITION_COLUMNS = ["jalali_year", "jalali_month"]
MANIFEST_NAME = "manifest.json"


def _require_pyarrow():
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise ImportError("Writing Parquet needs pyarrow (pip install pyarrow).") from exc
    return pa, pq


def _arrow_type(pa, name: str):
    return {"int64": pa.int64(), "int32": pa.int32(), "string": pa.string(), "date32": pa.date32(), "bool": pa.bool_()}[name]


def to_arrow_table(columns: dict[str, np.ndarray], spec: dict[str, str]):
    """Convert NumPy columns to an Arrow table with the explicit types of ``spec`` (None / NaT become nulls)."""
    pa, _ = _require_pyarrow()
    arrays = []
    for name, kind in spec.items():
        values = columns[name]
        arrow_type = _arrow_type(pa, kind)
        if values.dtype == object:  # nullable ints / strings are stored as Python objects with None
            arrays.append(pa.array(values.tolist(), type=arrow_type))
        else:
            arrays.append(pa.array(values, type=arrow_type, from_pandas=True))  # from_pandas: NaT becomes null
    return pa.table(arrays, names=list(spec))


def _regions_columns(regions) -> dict[str, np.ndarray]:
    return {
        "region_id": np.array([r.region_id for r in regions], dtype=np.int64),
        "province_fa": np.array([r.province_fa for r in regions]),
        "city_fa": np.array([r.city_fa for r in regions]),
        "area_fa": np.array([r.area_fa for r in regions]),
        "distribution_company_fa": np.array([r.distribution_company_fa for r in regions]),
        "climate_zone": np.array([r.climate_zone for r in regions]),
        "consumption_pattern_kwh": np.array([r.consumption_pattern_kwh for r in regions], dtype=np.int64),
    }


def _tier_columns(tariff) -> dict[str, np.ndarray]:
    rows = [(c.code, n, t) for c in tariff.categories.values() for n, t in enumerate(c.tiers, start=1)]
    to_kwh = np.empty(len(rows), dtype=object)
    to_kwh[:] = [t.to_kwh for _, _, t in rows]
    return {
        "category_code": np.array([code for code, _, _ in rows]),
        "tier_no": np.array([n for _, n, _ in rows], dtype=np.int64),
        "from_kwh": np.array([t.from_kwh for _, _, t in rows], dtype=np.int64),
        "to_kwh": to_kwh,
        "rate_rial": np.array([t.rate_rial for _, _, t in rows], dtype=np.int64),
        "source": np.array([t.source for _, _, t in rows]),
    }


def build_manifest(dataset, parquet_dir: Path | None) -> dict:
    p = dataset.params
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "seed": p.seed,
        "customers_requested": p.customers,
        "months": p.months,
        "end_jalali": f"{p.end_year}/{p.end_month:02d}",
        "as_of": p.as_of.isoformat(),
        "name_source": dataset.name_source,
        "parquet_dir": None if parquet_dir is None else str(parquet_dir),
        "checksums": checksums(dataset.bills, dataset.customers),
        "anomaly_labels": {
            str(k): int(v) for k, v in zip(*np.unique(np.array([str(x) for x in dataset.bill_extras["anomaly_type"]]), return_counts=True))
        },
    }


def write_manifest(directory: Path, manifest: dict) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / MANIFEST_NAME
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def read_manifest(directory: Path) -> dict:
    return json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))


def write_parquet(dataset, out_dir: Path, progress=None) -> dict[str, int]:
    """Write all four tables; the output directory is replaced. Returns the number of rows written per table."""
    _, pq = _require_pyarrow()
    say = progress or (lambda message: None)
    out = Path(out_dir)
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)

    small = {
        "regions": (_regions_columns(dataset.regions), REGION_SPEC),
        "tariff_tiers": (_tier_columns(dataset.tariff), TIER_SPEC),
        "customers": ({**dataset.customers, **dataset.customer_extras}, {**CUSTOMER_SPEC, **CUSTOMER_EXTRA_SPEC}),
    }
    counts: dict[str, int] = {}
    for name, (columns, spec) in small.items():
        table = to_arrow_table(columns, spec)
        (out / name).mkdir()
        pq.write_table(table, out / name / f"{name}.parquet")
        counts[name] = table.num_rows
        say(f"parquet: {name} ({table.num_rows:,} rows)")

    bills = to_arrow_table({**dataset.bills, **dataset.bill_extras}, {**BILL_SPEC, **BILL_EXTRA_SPEC})
    pq.write_to_dataset(bills, root_path=str(out / "bills"), partition_cols=PARTITION_COLUMNS)
    counts["bills"] = bills.num_rows
    say(f"parquet: bills ({bills.num_rows:,} rows, partitioned by {', '.join(PARTITION_COLUMNS)})")
    return counts


def parquet_checksums(out_dir: Path) -> dict:
    """Read the Parquet files back and compute the same figures as ``validate.checksums``."""
    import pyarrow.compute as pc
    import pyarrow.dataset as ds

    out = Path(out_dir)
    customers = ds.dataset(str(out / "customers"), format="parquet").to_table(columns=["customer_id"])
    bills = ds.dataset(str(out / "bills"), format="parquet", partitioning="hive").to_table(
        columns=["consumption_kwh", "consumption_charge", "total_amount", "payable_amount", "previous_credit", "payment_status"]
    )
    statuses = pc.value_counts(bills["payment_status"]).to_pylist()
    return {
        "customers": customers.num_rows,
        "bills": bills.num_rows,
        "sum_customer_id": int(pc.sum(customers["customer_id"]).as_py()),
        "sum_consumption_kwh": int(pc.sum(bills["consumption_kwh"]).as_py()),
        "sum_consumption_charge": int(pc.sum(bills["consumption_charge"]).as_py()),
        "sum_total_amount": int(pc.sum(bills["total_amount"]).as_py()),
        "sum_payable_amount": int(pc.sum(bills["payable_amount"]).as_py()),
        "sum_previous_credit": int(pc.sum(bills["previous_credit"]).as_py()),
        "status_counts": {row["values"]: row["counts"] for row in statuses},
    }


# the specs must cover the SQL columns exactly (checked by a unit test)
assert tuple(CUSTOMER_SPEC) == CUSTOMER_COLUMNS and tuple(BILL_SPEC) == BILL_COLUMNS
