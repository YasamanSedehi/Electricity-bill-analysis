"""Monthly electricity consumption per customer, including injected unusual patterns.

consumption(customer, month) = base kWh per 30 days            (category, climate, household size, random personality)
                             x seasonal multiplier             (climate zone curve; summer peak, strongest in hot regions)
                             x yearly growth                   (config: growth.annual)
                             x monthly noise                   (lognormal, mean 1)
                             x days in the billing period / 30

Four kinds of unusual behaviour are then injected and labelled (the labels go to the Parquet files only, so Phase 4
can measure the Spark detector against the truth): a one-off SPIKE, a run of ZERO months, SUSTAINED_HIGH usage
(e.g. unauthorised use or mining) and a SUSTAINED_DROP (e.g. meter tampering) lasting until the end of the data.
"""
from __future__ import annotations

import numpy as np

from billing_app.datagen.params import DataGenParams
from billing_app.domain.regions import CLIMATE_ZONES

ANOMALY_NAMES = (None, "SPIKE", "ZERO", "SUSTAINED_HIGH", "SUSTAINED_DROP")
NONE, SPIKE, ZERO, SUSTAINED_HIGH, SUSTAINED_DROP = range(5)


def seasonal_matrix(params: DataGenParams, category_index: np.ndarray, zone: np.ndarray, months_of_year: list[int]) -> np.ndarray:
    """Seasonal multiplier per customer and billed month, shape (customers, months)."""
    codes = params.category_codes
    table = np.ones((len(codes), len(CLIMATE_ZONES), 12))
    for k, code in enumerate(codes):
        spec = params.consumption[code]
        for z, name in enumerate(CLIMATE_ZONES):
            if spec.seasonality == "climate":
                table[k, z] = np.array(params.seasonality[name]) ** spec.seasonality_exponent
            elif spec.seasonality == "agricultural":
                table[k, z] = np.array(params.seasonality["AGRICULTURAL"]) ** spec.seasonality_exponent
    zone_index = np.zeros(len(zone), dtype=np.int64)
    for z, name in enumerate(CLIMATE_ZONES):
        zone_index[zone == name] = z
    month_index = np.array(months_of_year, dtype=np.int64) - 1
    return table[category_index[:, None], zone_index[:, None], month_index[None, :]]


def generate_consumption(
    params: DataGenParams,
    category_index: np.ndarray,
    zone: np.ndarray,
    base_kwh_30d: np.ndarray,
    months_of_year: list[int],
    days: np.ndarray,
    rng: np.random.Generator,
) -> tuple[np.ndarray, np.ndarray]:
    """Returns (kWh per bill, anomaly code per bill), both shaped (customers, months)."""
    n, m = days.shape
    season = seasonal_matrix(params, category_index, zone, months_of_year)
    growth = (1.0 + params.annual_growth) ** ((np.arange(m) - (m - 1)) / 12.0)
    noise_sigma = np.array([params.consumption[c].monthly_noise for c in params.category_codes])[category_index][:, None]
    noise = np.exp(noise_sigma * rng.standard_normal((n, m)) - noise_sigma**2 / 2)
    rate = base_kwh_30d[:, None] * season * growth[None, :] * noise  # kWh per 30 days

    labels = np.zeros((n, m), dtype=np.int8)
    a = params.anomalies
    month_axis = np.arange(m)[None, :]

    # one personality per customer: normal, zero run, sustained high or sustained drop
    draw = rng.random(n)
    zero_customer = draw < a.zero_customer_rate
    high_customer = (draw >= a.zero_customer_rate) & (draw < a.zero_customer_rate + a.sustained_high_customer_rate)
    drop_customer = (draw >= a.zero_customer_rate + a.sustained_high_customer_rate) & (
        draw < a.zero_customer_rate + a.sustained_high_customer_rate + a.sustained_drop_customer_rate
    )

    zero_start = rng.integers(0, m, size=n)
    zero_length = rng.integers(1, a.zero_run_max_months + 1, size=n)
    zero_mask = zero_customer[:, None] & (month_axis >= zero_start[:, None]) & (month_axis < (zero_start + zero_length)[:, None])
    rate = np.where(zero_mask, 0.0, rate)
    labels[zero_mask] = ZERO

    last_start = max(0, m - a.sustained_min_months)
    high_start = rng.integers(0, last_start + 1, size=n)
    high_factor = rng.uniform(*a.sustained_high_multiplier, size=n)
    high_mask = high_customer[:, None] & (month_axis >= high_start[:, None])
    rate = np.where(high_mask, rate * high_factor[:, None], rate)
    labels[high_mask] = SUSTAINED_HIGH

    drop_start = rng.integers(0, last_start + 1, size=n)
    drop_factor = rng.uniform(*a.sustained_drop_multiplier, size=n)
    drop_mask = drop_customer[:, None] & (month_axis >= drop_start[:, None])
    rate = np.where(drop_mask, rate * drop_factor[:, None], rate)
    labels[drop_mask] = SUSTAINED_DROP

    spike_mask = (rng.random((n, m)) < a.spike_bill_rate) & (labels == NONE)
    spike_factor = rng.uniform(*a.spike_multiplier, size=(n, m))
    rate = np.where(spike_mask, rate * spike_factor, rate)
    labels[spike_mask] = SPIKE

    kwh = np.maximum(0, np.rint(rate * days / 30.0)).astype(np.int64)
    return kwh, labels
