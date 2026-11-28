"""Parameters of the synthetic data generator, loaded from config/datagen.toml and validated."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from billing_app.config import PROJECT_ROOT
from billing_app.domain import jalali
from billing_app.domain.regions import CLIMATE_ZONES

DEFAULT_PARAMS_PATH = PROJECT_ROOT / "config" / "datagen.toml"
METER_TYPES = ("SMART", "DIGITAL", "ANALOG")
SEASONALITY_KINDS = ("climate", "agricultural", "flat")
PROFILE_ORDER = ("punctual", "occasional", "delinquent")  # fixed order so seeds give reproducible results


class DataGenError(ValueError):
    """datagen.toml is missing something or inconsistent."""


@dataclass(frozen=True, slots=True)
class ConsumptionSpec:
    median_kwh_30d: float
    sigma: float
    monthly_noise: float
    seasonality: str
    seasonality_exponent: float
    climate_scaled: bool
    household_scaled: bool


@dataclass(frozen=True, slots=True)
class ConnectionOption:
    phase: int
    amperage: int
    weight: float

    @property
    def contract_power_kw(self) -> int:
        """Amperage x 0.2 kW per phase (1 phase / 25 A = 5 kW, as on the sample bill)."""
        return max(1, int(round(self.amperage * 0.2 * self.phase)))


@dataclass(frozen=True, slots=True)
class MeterSpec:
    share: float
    estimated_probability: float


@dataclass(frozen=True, slots=True)
class PaymentProfile:
    share: float
    on_time: float
    late: float
    unpaid: float


@dataclass(frozen=True, slots=True)
class AnomalySpec:
    spike_bill_rate: float
    spike_multiplier: tuple[float, float]
    zero_customer_rate: float
    zero_run_max_months: int
    sustained_high_customer_rate: float
    sustained_high_multiplier: tuple[float, float]
    sustained_drop_customer_rate: float
    sustained_drop_multiplier: tuple[float, float]
    sustained_min_months: int


@dataclass(frozen=True, slots=True)
class DataGenParams:
    seed: int
    customers: int
    months: int
    end_year: int
    end_month: int
    as_of: date
    use_faker: bool
    annual_growth: float
    category_share: dict[str, float]
    consumption: dict[str, ConsumptionSpec]
    climate_factor: dict[str, float]
    seasonality: dict[str, tuple[float, ...]]
    household_probabilities: tuple[float, ...]
    household_slope: float
    connections: dict[str, tuple[ConnectionOption, ...]]
    meters: dict[str, MeterSpec]
    reading_day_min: int
    reading_day_max: int
    reading_jitter: int
    on_time_gamma_shape: float
    on_time_gamma_scale: float
    late_geometric_p: float
    late_max_days: int
    prepaid_share: float
    payment_profiles: dict[str, PaymentProfile]
    anomalies: AnomalySpec

    @property
    def category_codes(self) -> tuple[str, ...]:
        return tuple(self.category_share)


# ------------------------------------------------------------------ helpers
def _number(value, what: str, minimum: float | None = None, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DataGenError(f"{what} must be a number, got {value!r}")
    if minimum is not None and value < minimum:
        raise DataGenError(f"{what} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise DataGenError(f"{what} must be <= {maximum}, got {value}")
    return float(value)


def _integer(value, what: str, minimum: int | None = None, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DataGenError(f"{what} must be an integer, got {value!r}")
    _number(value, what, minimum, maximum)
    return value


def _flag(value, what: str) -> bool:
    if not isinstance(value, bool):
        raise DataGenError(f"{what} must be true or false, got {value!r}")
    return value


def _sums_to_one(values, what: str) -> None:
    total = sum(values)
    if abs(total - 1.0) > 1e-6:
        raise DataGenError(f"{what} must add up to 1, got {total:.6f}")


def _pair(value, what: str, minimum: float) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise DataGenError(f"{what} must be a [low, high] pair, got {value!r}")
    low, high = _number(value[0], f"{what}[0]", minimum), _number(value[1], f"{what}[1]", minimum)
    if low > high:
        raise DataGenError(f"{what}: low {low} is above high {high}")
    return low, high


def _section(raw: dict, name: str) -> dict:
    section = raw.get(name)
    if not isinstance(section, dict):
        raise DataGenError(f"datagen.toml is missing the [{name}] section")
    return section


def _parse_year_month(text, what: str) -> tuple[int, int]:
    try:
        year, month = str(text).strip().split("/")
        value = jalali.JalaliDate(int(year), int(month), 1)
    except (ValueError, TypeError) as exc:
        raise DataGenError(f"{what} must look like '1405/08', got {text!r}") from exc
    return value.year, value.month


# ------------------------------------------------------------------ parsing
def parse_params(raw: dict) -> DataGenParams:
    general = _section(raw, "general")
    seed = _integer(general.get("seed"), "general.seed", 0)
    customers = _integer(general.get("customers"), "general.customers", 1)
    months = _integer(general.get("months"), "general.months", 1, 120)
    end_year, end_month = _parse_year_month(general.get("end_jalali"), "general.end_jalali")
    try:
        as_of = jalali.JalaliDate.parse(str(general.get("as_of"))).to_gregorian()
    except ValueError as exc:
        raise DataGenError(f"general.as_of must look like '1405/09/01': {exc}") from exc
    use_faker = _flag(general.get("use_faker", True), "general.use_faker")
    annual_growth = _number(_section(raw, "growth").get("annual"), "growth.annual", -0.5, 1.0)

    category_share = {code: _number(v, f"category_share.{code}", 0.0, 1.0) for code, v in _section(raw, "category_share").items()}
    _sums_to_one(category_share.values(), "category_share")

    consumption = {}
    for code, entry in _section(raw, "consumption").items():
        kind = entry.get("seasonality")
        if kind not in SEASONALITY_KINDS:
            raise DataGenError(f"consumption.{code}.seasonality must be one of {SEASONALITY_KINDS}, got {kind!r}")
        consumption[code] = ConsumptionSpec(
            median_kwh_30d=_number(entry.get("median_kwh_30d"), f"consumption.{code}.median_kwh_30d", 1),
            sigma=_number(entry.get("sigma"), f"consumption.{code}.sigma", 0, 3),
            monthly_noise=_number(entry.get("monthly_noise"), f"consumption.{code}.monthly_noise", 0, 2),
            seasonality=kind,
            seasonality_exponent=_number(entry.get("seasonality_exponent"), f"consumption.{code}.seasonality_exponent", 0, 3),
            climate_scaled=_flag(entry.get("climate_scaled"), f"consumption.{code}.climate_scaled"),
            household_scaled=_flag(entry.get("household_scaled"), f"consumption.{code}.household_scaled"),
        )

    climate_factor = {zone: _number(_section(raw, "climate_factor").get(zone), f"climate_factor.{zone}", 0.1, 10) for zone in CLIMATE_ZONES}

    seasonality = {}
    for name, values in _section(raw, "seasonality").items():
        if not isinstance(values, list) or len(values) != 12:
            raise DataGenError(f"seasonality.{name} must list 12 monthly multipliers")
        seasonality[name] = tuple(_number(v, f"seasonality.{name}", 0.0) for v in values)
    missing = [z for z in (*CLIMATE_ZONES, "AGRICULTURAL") if z not in seasonality]
    if missing:
        raise DataGenError(f"seasonality is missing curves for: {missing}")

    household = _section(raw, "household")
    household_probabilities = tuple(_number(p, "household.probabilities", 0.0, 1.0) for p in household.get("probabilities", []))
    if not household_probabilities:
        raise DataGenError("household.probabilities must not be empty")
    _sums_to_one(household_probabilities, "household.probabilities")
    household_slope = _number(household.get("slope"), "household.slope", 0.0, 0.5)

    connections = {}
    for code, options in _section(raw, "connections").items():
        parsed = []
        for option in options:
            if not isinstance(option, list) or len(option) != 3:
                raise DataGenError(f"connections.{code}: each option must be [phase, amperage, weight], got {option!r}")
            phase = _integer(option[0], f"connections.{code} phase")
            if phase not in (1, 3):
                raise DataGenError(f"connections.{code}: phase must be 1 or 3, got {phase}")
            parsed.append(ConnectionOption(phase, _integer(option[1], f"connections.{code} amperage", 1), _number(option[2], f"connections.{code} weight", 0.0, 1.0)))
        _sums_to_one([o.weight for o in parsed], f"connections.{code} weights")
        connections[code] = tuple(parsed)

    meters = {}
    for name in METER_TYPES:
        entry = _section(raw, "meters").get(name)
        if not isinstance(entry, dict):
            raise DataGenError(f"datagen.toml is missing [meters.{name}]")
        meters[name] = MeterSpec(_number(entry.get("share"), f"meters.{name}.share", 0, 1), _number(entry.get("estimated_probability"), f"meters.{name}.estimated_probability", 0, 1))
    _sums_to_one([m.share for m in meters.values()], "meter shares")

    reading = _section(raw, "reading")
    day_min = _integer(reading.get("day_min"), "reading.day_min", 1, 28)
    day_max = _integer(reading.get("day_max"), "reading.day_max", 1, 28)
    jitter = _integer(reading.get("jitter"), "reading.jitter", 0, 5)
    if day_min > day_max:
        raise DataGenError("reading.day_min must not exceed reading.day_max")

    payment = _section(raw, "payment")
    profiles = {}
    for name in PROFILE_ORDER:
        entry = _section(payment, "profiles").get(name)
        if not isinstance(entry, dict):
            raise DataGenError(f"datagen.toml is missing [payment.profiles.{name}]")
        profile = PaymentProfile(*(_number(entry.get(key), f"payment.profiles.{name}.{key}", 0, 1) for key in ("share", "on_time", "late", "unpaid")))
        if abs(profile.on_time + profile.late + profile.unpaid - 1.0) > 1e-6:
            raise DataGenError(f"payment.profiles.{name}: on_time + late + unpaid must add up to 1")
        profiles[name] = profile
    _sums_to_one([p.share for p in profiles.values()], "payment profile shares")

    a = _section(raw, "anomalies")
    anomalies = AnomalySpec(
        spike_bill_rate=_number(a.get("spike_bill_rate"), "anomalies.spike_bill_rate", 0, 1),
        spike_multiplier=_pair(a.get("spike_multiplier"), "anomalies.spike_multiplier", 1.0),
        zero_customer_rate=_number(a.get("zero_customer_rate"), "anomalies.zero_customer_rate", 0, 1),
        zero_run_max_months=_integer(a.get("zero_run_max_months"), "anomalies.zero_run_max_months", 1, 12),
        sustained_high_customer_rate=_number(a.get("sustained_high_customer_rate"), "anomalies.sustained_high_customer_rate", 0, 1),
        sustained_high_multiplier=_pair(a.get("sustained_high_multiplier"), "anomalies.sustained_high_multiplier", 1.0),
        sustained_drop_customer_rate=_number(a.get("sustained_drop_customer_rate"), "anomalies.sustained_drop_customer_rate", 0, 1),
        sustained_drop_multiplier=_pair(a.get("sustained_drop_multiplier"), "anomalies.sustained_drop_multiplier", 0.0),
        sustained_min_months=_integer(a.get("sustained_min_months"), "anomalies.sustained_min_months", 1, 12),
    )
    if anomalies.zero_customer_rate + anomalies.sustained_high_customer_rate + anomalies.sustained_drop_customer_rate > 1:
        raise DataGenError("the customer-level anomaly rates must add up to at most 1")

    if set(category_share) != set(consumption) or set(category_share) != set(connections):
        raise DataGenError(
            "category_share, consumption and connections must list the same categories "
            f"(got {sorted(category_share)}, {sorted(consumption)}, {sorted(connections)})"
        )

    last_reading = jalali.JalaliDate(end_year, end_month, min(jalali.days_in_month(end_year, end_month), day_max + jitter)).to_gregorian()
    if as_of < last_reading:
        raise DataGenError(f"general.as_of ({as_of}) is before the last reading date ({last_reading}); move it later")

    return DataGenParams(
        seed=seed, customers=customers, months=months, end_year=end_year, end_month=end_month, as_of=as_of,
        use_faker=use_faker, annual_growth=annual_growth, category_share=category_share, consumption=consumption,
        climate_factor=climate_factor, seasonality=seasonality, household_probabilities=household_probabilities,
        household_slope=household_slope, connections=connections, meters=meters, reading_day_min=day_min,
        reading_day_max=day_max, reading_jitter=jitter,
        on_time_gamma_shape=_number(payment.get("on_time_gamma_shape"), "payment.on_time_gamma_shape", 0.1),
        on_time_gamma_scale=_number(payment.get("on_time_gamma_scale"), "payment.on_time_gamma_scale", 0.1),
        late_geometric_p=_number(payment.get("late_geometric_p"), "payment.late_geometric_p", 0.001, 1.0),
        late_max_days=_integer(payment.get("late_max_days"), "payment.late_max_days", 1, 365),
        prepaid_share=_number(payment.get("prepaid_share"), "payment.prepaid_share", 0, 1),
        payment_profiles=profiles, anomalies=anomalies,
    )


def load_params(path: str | os.PathLike | None = None) -> DataGenParams:
    params_path = Path(path or os.environ.get("BILLING_DATAGEN", DEFAULT_PARAMS_PATH))
    if not params_path.exists():
        raise FileNotFoundError(f"Generator parameter file not found: {params_path}")
    try:
        with params_path.open("rb") as handle:
            raw = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise DataGenError(f"{params_path} is not valid TOML: {exc}") from exc
    return parse_params(raw)


def with_overrides(params: DataGenParams, *, customers: int | None = None, months: int | None = None,
                   seed: int | None = None, use_faker: bool | None = None) -> DataGenParams:
    """Copy of ``params`` with command-line overrides applied (validated)."""
    changes = {}
    if customers is not None:
        changes["customers"] = _integer(customers, "customers", 1)
    if months is not None:
        changes["months"] = _integer(months, "months", 1, 120)
    if seed is not None:
        changes["seed"] = _integer(seed, "seed", 0)
    if use_faker is not None:
        changes["use_faker"] = bool(use_faker)
    return replace(params, **changes)
