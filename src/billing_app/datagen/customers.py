"""Generates the customers table (vectorised) plus the hidden variables that drive their bills.

Customers are returned sorted by ``customer_id`` so that every later per-customer matrix, and therefore the bills
table, is in the order of the clustered index of ``dbo.bills`` (customer, year, month).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np

from billing_app.datagen import names_fa
from billing_app.datagen.params import METER_TYPES, PROFILE_ORDER, DataGenError, DataGenParams
from billing_app.db.rows import CUSTOMER_COLUMNS
from billing_app.domain.regions import Region
from billing_app.domain.tariff import Tariff

ID_LOW, ID_HIGH = 1_000_000_000, 9_999_999_999
INSTALL_FIRST = date(1981, 3, 21).toordinal()
INSTALL_LAST = date(2025, 3, 20).toordinal()


@dataclass
class Customers:
    table: dict[str, np.ndarray]  # columns in CUSTOMER_COLUMNS order (what goes into SQL Server)
    latent: dict[str, np.ndarray]  # hidden drivers of behaviour (some are written to Parquet as ground truth)
    name_source: str


def unique_ids(rng: np.random.Generator, n: int) -> np.ndarray:
    """``n`` distinct 10-digit customer IDs, sorted ascending."""
    if n > (ID_HIGH - ID_LOW) // 10:
        raise DataGenError(f"{n} customers do not fit comfortably into the 10-digit ID space")
    ids = np.empty(0, dtype=np.int64)
    while ids.size < n:
        extra = rng.integers(ID_LOW, ID_HIGH + 1, size=int((n - ids.size) * 1.1) + 16, dtype=np.int64)
        ids = np.unique(np.concatenate([ids, extra]))
    return np.sort(rng.choice(ids, size=n, replace=False))


def generate_customers(
    params: DataGenParams,
    regions: list[Region],
    tariff: Tariff,
    rng: np.random.Generator,
    text_rng: np.random.Generator,
    pools: names_fa.NamePools,
) -> Customers:
    n = params.customers
    codes = params.category_codes
    unknown = sorted(set(codes) - set(tariff.category_codes))
    if unknown:
        raise DataGenError(f"datagen.toml uses categories that tariff.json does not define: {unknown}")

    customer_id = unique_ids(rng, n)

    # ---- where they live
    weights = np.array([r.weight for r in regions], dtype=float)
    region_index = rng.choice(len(regions), size=n, p=weights / weights.sum())
    region_id = np.array([r.region_id for r in regions], dtype=np.int64)[region_index]
    province = np.array([r.province_fa for r in regions])[region_index]
    city = np.array([r.city_fa for r in regions])[region_index]
    area = np.array([r.area_fa for r in regions])[region_index]
    climate_factor = np.array([params.climate_factor[r.climate_zone] for r in regions])[region_index]
    zone = np.array([r.climate_zone for r in regions])[region_index]

    # ---- what they are
    shares = np.array([params.category_share[c] for c in codes])
    category_index = rng.choice(len(codes), size=n, p=shares / shares.sum())
    category = np.array(codes)[category_index]

    phase = np.zeros(n, dtype=np.int64)
    amperage = np.zeros(n, dtype=np.int64)
    power_kw = np.zeros(n, dtype=np.int64)
    for k, code in enumerate(codes):
        rows = np.flatnonzero(category_index == k)
        options = params.connections[code]
        pick = rng.choice(len(options), size=rows.size, p=[o.weight for o in options])
        phase[rows] = np.array([o.phase for o in options])[pick]
        amperage[rows] = np.array([o.amperage for o in options])[pick]
        power_kw[rows] = np.array([o.contract_power_kw for o in options])[pick]

    meter_share = np.array([params.meters[m].share for m in METER_TYPES])
    meter_type = np.array(METER_TYPES)[rng.choice(len(METER_TYPES), size=n, p=meter_share)]
    meter_serial = np.array([str(v) for v in rng.integers(10**13, 10**14, size=n).tolist()])
    install_ordinal = rng.integers(INSTALL_FIRST, INSTALL_LAST + 1, size=n)
    install_date = (install_ordinal - date(1970, 1, 1).toordinal()).astype("datetime64[D]")

    household = np.zeros(n, dtype=np.int64)  # 0 = not applicable
    residential = np.flatnonzero(category == "RESIDENTIAL")
    if residential.size:
        probs = np.array(params.household_probabilities)
        household[residential] = rng.choice(len(probs), size=residential.size, p=probs) + 1
    household_column = np.full(n, None, dtype=object)
    household_column[residential] = household[residential].tolist()

    bill_identifier = np.array([f"{cid}{(cid * 7919) % 1000:03d}" for cid in customer_id.tolist()])  # 10 + 3 digits, unique

    # ---- how much they consume (30-day kWh before seasonality)
    spec = [params.consumption[c] for c in codes]
    median = np.array([s.median_kwh_30d for s in spec])[category_index]
    sigma = np.array([s.sigma for s in spec])[category_index]
    scaled_by_climate = np.array([s.climate_scaled for s in spec])[category_index]
    scaled_by_household = np.array([s.household_scaled for s in spec])[category_index]
    base_kwh = median * np.exp(sigma * rng.standard_normal(n))
    base_kwh *= np.where(scaled_by_climate, climate_factor, 1.0)
    base_kwh *= np.where(scaled_by_household & (household > 0), np.maximum(0.2, 1 + params.household_slope * (household - 3)), 1.0)

    # ---- how they behave
    profile_share = np.array([params.payment_profiles[p].share for p in PROFILE_ORDER])
    profile_index = rng.choice(len(PROFILE_ORDER), size=n, p=profile_share)
    prepaid = rng.random(n) < params.prepaid_share
    reading_day = rng.integers(params.reading_day_min, params.reading_day_max + 1, size=n)

    table = {
        "customer_id": customer_id,
        "full_name_fa": np.array(names_fa.customer_names(text_rng, category, pools)),
        "address_fa": np.array(names_fa.addresses(text_rng, province, city, area)),
        "region_id": region_id,
        "category_code": category,
        "bill_identifier": bill_identifier,
        "phase": phase,
        "amperage": amperage,
        "contract_power_kw": power_kw,
        "meter_type": meter_type,
        "meter_serial": meter_serial,
        "install_date": install_date,
        "household_count": household_column,
    }
    assert tuple(table) == CUSTOMER_COLUMNS, "generate_customers() is out of sync with CUSTOMER_COLUMNS"

    latent = {
        "category_index": category_index,
        "zone": zone,
        "region_index": region_index,
        "base_kwh_30d": base_kwh,
        "household": household,
        "payment_profile": np.array(PROFILE_ORDER)[profile_index],
        "payment_profile_index": profile_index,
        "prepaid": prepaid,
        "reading_day": reading_day,
        "install_ordinal": install_ordinal,
    }
    return Customers(table=table, latent=latent, name_source=pools.source)
