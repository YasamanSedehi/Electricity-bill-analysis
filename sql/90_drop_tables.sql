-- Drops every table in dependency order. Used by `scripts/setup_db.py --reset`. DESTROYS ALL DATA.
-- The analytics_* tables are derived data without foreign keys, so they can go first.
DROP TABLE IF EXISTS dbo.analytics_runs;
GO
DROP TABLE IF EXISTS dbo.analytics_kpis;
GO
DROP TABLE IF EXISTS dbo.analytics_monthly;
GO
DROP TABLE IF EXISTS dbo.analytics_yearly;
GO
DROP TABLE IF EXISTS dbo.analytics_category;
GO
DROP TABLE IF EXISTS dbo.analytics_province;
GO
DROP TABLE IF EXISTS dbo.analytics_region;
GO
DROP TABLE IF EXISTS dbo.analytics_zone_monthly;
GO
DROP TABLE IF EXISTS dbo.analytics_top_customers;
GO
DROP TABLE IF EXISTS dbo.analytics_distribution;
GO
DROP TABLE IF EXISTS dbo.analytics_unpaid_aging;
GO
DROP TABLE IF EXISTS dbo.analytics_top_debtors;
GO
DROP TABLE IF EXISTS dbo.analytics_anomalies;
GO
DROP TABLE IF EXISTS dbo.analytics_anomaly_eval;
GO
DROP TABLE IF EXISTS dbo.bills;
GO
DROP TABLE IF EXISTS dbo.customers;
GO
DROP TABLE IF EXISTS dbo.tariff_tiers;
GO
DROP TABLE IF EXISTS dbo.tariff_categories;
GO
DROP TABLE IF EXISTS dbo.regions;
GO
