"""Tariff data model: tiers and fee rules per customer category, loaded from config/tariff.json.

Everything is an integer (rial, or a fixed-point rate), so billing arithmetic is exact.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from billing_app.config import PROJECT_ROOT

DEFAULT_TARIFF_PATH = PROJECT_ROOT / "config" / "tariff.json"
VALID_SOURCES = ("sample_bill", "calibrated", "placeholder", "synthetic")


class TariffError(ValueError):
    """The tariff file is missing something or internally inconsistent."""


@dataclass(frozen=True, slots=True)
class Tier:
    from_kwh: int
    to_kwh: int | None  # None = no upper limit
    rate_rial: int  # rial per kWh
    source: str = "synthetic"


@dataclass(frozen=True, slots=True)
class FeeRules:
    subscription_deci_rial_per_kw_30d: int  # tenths of a rial per kW of contract power per 30 days
    fuel_milli_rial_per_kwh: int  # thousandths of a rial per kWh consumed
    vat_bp: int  # basis points (1000 = 10 %)
    levy_bp: int
    insurance_rial_per_day: int


@dataclass(frozen=True, slots=True)
class CategoryTariff:
    code: str
    name_fa: str
    name_en: str
    tariff_code: str | None  # the number printed on the bill (only known for residential)
    activity_fa: str
    tiers: tuple[Tier, ...]
    fees: FeeRules


@dataclass(frozen=True, slots=True)
class Tariff:
    snapshot: str
    days_per_month: int
    payable_rounding_rial: int
    due_days_after_reading: int
    categories: dict[str, CategoryTariff]

    def category(self, code: str) -> CategoryTariff:
        try:
            return self.categories[code]
        except KeyError:
            raise TariffError(f"unknown customer category {code!r}; known: {sorted(self.categories)}") from None

    @property
    def category_codes(self) -> tuple[str, ...]:
        return tuple(self.categories)


def _require_int(value, what: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TariffError(f"{what} must be an integer, got {value!r}")
    if value < minimum:
        raise TariffError(f"{what} must be >= {minimum}, got {value}")
    return value


def _parse_tiers(code: str, raw_tiers: list) -> tuple[Tier, ...]:
    if not raw_tiers:
        raise TariffError(f"{code}: at least one tier is required")
    tiers: list[Tier] = []
    for i, raw in enumerate(raw_tiers, start=1):
        where = f"{code} tier {i}"
        from_kwh = _require_int(raw.get("from_kwh"), f"{where} from_kwh")
        to_raw = raw.get("to_kwh")
        to_kwh = None if to_raw is None else _require_int(to_raw, f"{where} to_kwh", minimum=1)
        rate = _require_int(raw.get("rate_rial"), f"{where} rate_rial", minimum=1)
        source = raw.get("source", "synthetic")
        if source not in VALID_SOURCES:
            raise TariffError(f"{where}: source must be one of {VALID_SOURCES}, got {source!r}")
        tiers.append(Tier(from_kwh, to_kwh, rate, source))

    if tiers[0].from_kwh != 0:
        raise TariffError(f"{code}: the first tier must start at 0 kWh")
    for previous, current in zip(tiers, tiers[1:]):
        if previous.to_kwh is None:
            raise TariffError(f"{code}: only the last tier may be open-ended")
        if previous.to_kwh != current.from_kwh:
            raise TariffError(f"{code}: tiers must be contiguous ({previous.to_kwh} != {current.from_kwh})")
        if current.rate_rial < previous.rate_rial:
            raise TariffError(f"{code}: rates must not decrease from one tier to the next")
    if tiers[-1].to_kwh is not None:
        raise TariffError(f"{code}: the last tier must be open-ended (to_kwh = null)")
    for tier in tiers:
        if tier.to_kwh is not None and tier.to_kwh <= tier.from_kwh:
            raise TariffError(f"{code}: tier {tier.from_kwh}-{tier.to_kwh} is empty or reversed")
    return tuple(tiers)


def _parse_fees(raw: dict) -> FeeRules:
    return FeeRules(
        subscription_deci_rial_per_kw_30d=_require_int(raw.get("subscription_deci_rial_per_kw_30d"), "fees.subscription_deci_rial_per_kw_30d"),
        fuel_milli_rial_per_kwh=_require_int(raw.get("fuel_milli_rial_per_kwh"), "fees.fuel_milli_rial_per_kwh"),
        vat_bp=_require_int(raw.get("vat_bp"), "fees.vat_bp"),
        levy_bp=_require_int(raw.get("levy_bp"), "fees.levy_bp"),
        insurance_rial_per_day=_require_int(raw.get("insurance_rial_per_day"), "fees.insurance_rial_per_day"),
    )


def parse_tariff(raw: dict) -> Tariff:
    fees = _parse_fees(raw.get("fees", {}))
    categories: dict[str, CategoryTariff] = {}
    for code, entry in raw.get("categories", {}).items():
        categories[code] = CategoryTariff(
            code=code,
            name_fa=str(entry["name_fa"]),
            name_en=str(entry["name_en"]),
            tariff_code=None if entry.get("tariff_code") is None else str(entry["tariff_code"]),
            activity_fa=str(entry.get("activity_fa", "")),
            tiers=_parse_tiers(code, entry.get("tiers", [])),
            fees=fees,
        )
    if not categories:
        raise TariffError("the tariff file defines no categories")
    return Tariff(
        snapshot=str(raw.get("snapshot", "")),
        days_per_month=_require_int(raw.get("days_per_month"), "days_per_month", minimum=1),
        payable_rounding_rial=_require_int(raw.get("payable_rounding_rial"), "payable_rounding_rial", minimum=1),
        due_days_after_reading=_require_int(raw.get("due_days_after_reading"), "due_days_after_reading"),
        categories=categories,
    )


def load_tariff(path: str | os.PathLike | None = None) -> Tariff:
    tariff_path = Path(path or os.environ.get("BILLING_TARIFF", DEFAULT_TARIFF_PATH))
    if not tariff_path.exists():
        raise FileNotFoundError(f"Tariff file not found: {tariff_path}")
    try:
        with tariff_path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except json.JSONDecodeError as exc:
        raise TariffError(f"{tariff_path} is not valid JSON: {exc}") from exc
    return parse_tariff(raw)
