"""Loads the reference tables (categories, tiers, regions) from config/tariff.json and config/regions.json.

Idempotent: existing rows are updated to the file's values, missing rows are inserted, so editing a
JSON file and running ``scripts/setup_db.py`` again keeps the database in sync. Rows that were removed
from a file are left alone (customers may reference them).
"""
from __future__ import annotations

from billing_app.domain.regions import Region
from billing_app.domain.tariff import Tariff


def seed_categories(cursor, tariff: Tariff) -> int:
    existing = {row[0] for row in cursor.execute("SELECT category_code FROM dbo.tariff_categories").fetchall()}
    for category in tariff.categories.values():
        values = (category.name_fa, category.name_en, category.tariff_code, category.activity_fa)
        if category.code in existing:
            cursor.execute(
                "UPDATE dbo.tariff_categories SET name_fa = ?, name_en = ?, tariff_code = ?, activity_fa = ? "
                "WHERE category_code = ?",
                *values, category.code,
            )
        else:
            cursor.execute(
                "INSERT INTO dbo.tariff_categories (category_code, name_fa, name_en, tariff_code, activity_fa) "
                "VALUES (?, ?, ?, ?, ?)",
                category.code, *values,
            )
    return len(tariff.categories)


def seed_tiers(cursor, tariff: Tariff) -> int:
    count = 0
    for category in tariff.categories.values():
        cursor.execute("DELETE FROM dbo.tariff_tiers WHERE category_code = ?", category.code)
        for number, tier in enumerate(category.tiers, start=1):
            cursor.execute(
                "INSERT INTO dbo.tariff_tiers (category_code, tier_no, from_kwh, to_kwh, rate_rial, source) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                category.code, number, tier.from_kwh, tier.to_kwh, tier.rate_rial, tier.source,
            )
            count += 1
    return count


def seed_regions(cursor, regions: list[Region]) -> int:
    existing = {row[0] for row in cursor.execute("SELECT region_id FROM dbo.regions").fetchall()}
    for region in regions:
        values = (
            region.province_fa, region.city_fa, region.area_fa, region.distribution_company_fa,
            region.climate_zone, region.consumption_pattern_kwh,
        )
        if region.region_id in existing:
            cursor.execute(
                "UPDATE dbo.regions SET province_fa = ?, city_fa = ?, area_fa = ?, distribution_company_fa = ?, "
                "climate_zone = ?, consumption_pattern_kwh = ? WHERE region_id = ?",
                *values, region.region_id,
            )
        else:
            cursor.execute(
                "INSERT INTO dbo.regions (region_id, province_fa, city_fa, area_fa, distribution_company_fa, "
                "climate_zone, consumption_pattern_kwh) VALUES (?, ?, ?, ?, ?, ?, ?)",
                region.region_id, *values,
            )
    return len(regions)


def seed_reference_data(conn, tariff: Tariff, regions: list[Region]) -> dict[str, int]:
    """Seed everything in one transaction. ``conn`` must not be in autocommit mode."""
    cursor = conn.cursor()
    try:
        counts = {
            "tariff_categories": seed_categories(cursor, tariff),
            "tariff_tiers": seed_tiers(cursor, tariff),
            "regions": seed_regions(cursor, regions),
        }
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return counts
