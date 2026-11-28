"""Regions reference data: loads config/regions.json and expands it into one row per electricity area.

``region_id`` is assigned sequentially (1, 2, 3, ...) in file order, so the SQL table, the Parquet
files and the generator always agree on the IDs without needing an IDENTITY column.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from billing_app.config import PROJECT_ROOT

DEFAULT_REGIONS_PATH = PROJECT_ROOT / "config" / "regions.json"
CLIMATE_ZONES = ("COLD", "TEMPERATE", "MODERATE_HUMID", "HOT_DRY", "HOT_HUMID")
FIRST_TEHRAN_AREA = "بیهقی"  # taken from the sample bill

_TO_PERSIAN_DIGITS = str.maketrans("0123456789", "".join(chr(0x06F0 + i) for i in range(10)))


class RegionsError(ValueError):
    """The regions file is missing something or internally inconsistent."""


@dataclass(frozen=True, slots=True)
class Region:
    region_id: int
    province_fa: str
    city_fa: str
    area_fa: str
    distribution_company_fa: str
    climate_zone: str
    consumption_pattern_kwh: int
    weight: float  # this area's share of customers (province weight divided equally between its areas)


def _area_name(province: str, number: int) -> str:
    if province == "تهران" and number == 1:
        return FIRST_TEHRAN_AREA
    return "منطقه " + str(number).translate(_TO_PERSIAN_DIGITS)


def _require_int(value, what: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise RegionsError(f"{what} must be an integer >= {minimum}, got {value!r}")
    return value


def parse_regions(raw: dict) -> list[Region]:
    provinces = raw.get("provinces")
    if not provinces:
        raise RegionsError("the regions file defines no provinces")

    seen_provinces: set[str] = set()
    regions: list[Region] = []
    for entry in provinces:
        province = str(entry.get("province_fa", "")).strip()
        city = str(entry.get("city_fa", "")).strip()
        if not province or not city:
            raise RegionsError(f"every entry needs province_fa and city_fa: {entry!r}")
        if province in seen_provinces:
            raise RegionsError(f"duplicate province {province!r}")
        seen_provinces.add(province)

        zone = entry.get("climate_zone")
        if zone not in CLIMATE_ZONES:
            raise RegionsError(f"{province}: climate_zone must be one of {CLIMATE_ZONES}, got {zone!r}")
        pattern = _require_int(entry.get("pattern_kwh"), f"{province}: pattern_kwh", 1)
        weight = _require_int(entry.get("weight"), f"{province}: weight", 1)
        areas = _require_int(entry.get("areas"), f"{province}: areas", 1)
        company = str(entry.get("company_fa") or f"توزیع نیروی برق استان {province}")

        for number in range(1, areas + 1):
            regions.append(
                Region(
                    region_id=len(regions) + 1,
                    province_fa=province,
                    city_fa=city,
                    area_fa=_area_name(province, number),
                    distribution_company_fa=company,
                    climate_zone=zone,
                    consumption_pattern_kwh=pattern,
                    weight=weight / areas,
                )
            )
    return regions


def load_regions(path: str | os.PathLike | None = None) -> list[Region]:
    regions_path = Path(path or os.environ.get("BILLING_REGIONS", DEFAULT_REGIONS_PATH))
    if not regions_path.exists():
        raise FileNotFoundError(f"Regions file not found: {regions_path}")
    try:
        with regions_path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except json.JSONDecodeError as exc:
        raise RegionsError(f"{regions_path} is not valid JSON: {exc}") from exc
    return parse_regions(raw)
