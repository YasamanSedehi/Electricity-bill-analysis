-- Result tables of the Spark analytics (Phase 4). Safe to run repeatedly.
-- These tables are DERIVED data: scripts/run_analytics.py deletes and refills them (in one transaction) on every run,
-- so the admin dashboard always reads a complete, consistent set. analytics_runs keeps one row per run (history).
-- Column order must match src/billing_app/analytics/spec.py (checked by a unit test).

IF OBJECT_ID(N'dbo.analytics_runs', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analytics_runs (
        run_id            INT            NOT NULL,
        engine            VARCHAR(10)    NOT NULL,   -- spark or pandas
        started_at        DATETIME2(0)   NOT NULL,
        finished_at       DATETIME2(0)   NOT NULL,
        duration_seconds  DECIMAL(10,2)  NOT NULL,
        source            NVARCHAR(260)  NOT NULL,   -- the Parquet directory that was analysed
        bills_read        BIGINT         NOT NULL,
        customers_read    BIGINT         NOT NULL,
        spark_version     VARCHAR(20)    NULL,
        notes             NVARCHAR(400)  NULL,
        CONSTRAINT PK_analytics_runs PRIMARY KEY CLUSTERED (run_id)
    );
END
GO

-- Headline numbers (total customers, revenue, unpaid, ...). One row per KPI.
IF OBJECT_ID(N'dbo.analytics_kpis', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analytics_kpis (
        kpi_key    VARCHAR(60)    NOT NULL,
        kpi_value  DECIMAL(24,4)  NOT NULL,
        unit       VARCHAR(20)    NOT NULL,
        CONSTRAINT PK_analytics_kpis PRIMARY KEY CLUSTERED (kpi_key)
    );
END
GO

-- Consumption and payments per Jalali month (monthly trend, month-over-month change).
IF OBJECT_ID(N'dbo.analytics_monthly', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analytics_monthly (
        jalali_year          SMALLINT       NOT NULL,
        jalali_month         TINYINT        NOT NULL,
        bills                BIGINT         NOT NULL,
        total_kwh            BIGINT         NOT NULL,
        avg_kwh_per_bill     DECIMAL(14,2)  NOT NULL,
        total_billed         BIGINT         NOT NULL,
        collected_amount     BIGINT         NOT NULL,
        unpaid_amount        BIGINT         NOT NULL,
        paid_on_time_bills   BIGINT         NOT NULL,
        paid_late_bills      BIGINT         NOT NULL,
        unpaid_bills         BIGINT         NOT NULL,
        settled_bills        BIGINT         NOT NULL,
        kwh_change_pct       DECIMAL(12,2)  NULL,      -- change of total_kwh against the previous month
        CONSTRAINT PK_analytics_monthly PRIMARY KEY CLUSTERED (jalali_year, jalali_month)
    );
END
GO

-- Yearly trend. months_covered says how much of the year the data contains; avg_kwh_per_month compares partial years fairly.
IF OBJECT_ID(N'dbo.analytics_yearly', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analytics_yearly (
        jalali_year        SMALLINT       NOT NULL,
        months_covered     TINYINT        NOT NULL,
        bills              BIGINT         NOT NULL,
        total_kwh          BIGINT         NOT NULL,
        avg_kwh_per_bill   DECIMAL(14,2)  NULL,
        avg_kwh_per_month  DECIMAL(18,2)  NOT NULL,
        total_billed       BIGINT         NOT NULL,
        CONSTRAINT PK_analytics_yearly PRIMARY KEY CLUSTERED (jalali_year)
    );
END
GO

IF OBJECT_ID(N'dbo.analytics_category', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analytics_category (
        category_code     VARCHAR(20)    NOT NULL,
        customers         BIGINT         NOT NULL,
        bills             BIGINT         NOT NULL,
        total_kwh         BIGINT         NOT NULL,
        avg_kwh_per_bill  DECIMAL(14,2)  NOT NULL,
        total_billed      BIGINT         NOT NULL,
        unpaid_amount     BIGINT         NOT NULL,
        unpaid_rate_pct   DECIMAL(7,2)   NOT NULL,
        CONSTRAINT PK_analytics_category PRIMARY KEY CLUSTERED (category_code)
    );
END
GO

-- Consumption by province (31 rows) and by electricity area (83 rows).
IF OBJECT_ID(N'dbo.analytics_province', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analytics_province (
        province_fa              NVARCHAR(50)   NOT NULL,
        climate_zone             VARCHAR(20)    NOT NULL,
        customers                BIGINT         NOT NULL,
        bills                    BIGINT         NOT NULL,
        total_kwh                BIGINT         NOT NULL,
        avg_kwh_per_bill         DECIMAL(14,2)  NOT NULL,
        residential_avg_kwh_30d  DECIMAL(10,2)  NULL,
        pct_over_pattern         DECIMAL(7,2)   NULL,      -- share of residential bills above the regional consumption pattern
        total_billed             BIGINT         NOT NULL,
        unpaid_amount            BIGINT         NOT NULL,
        overdue_amount           BIGINT         NOT NULL,
        CONSTRAINT PK_analytics_province PRIMARY KEY CLUSTERED (province_fa)
    );
END
GO

IF OBJECT_ID(N'dbo.analytics_region', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analytics_region (
        region_id            INT            NOT NULL,
        province_fa          NVARCHAR(50)   NOT NULL,
        area_fa              NVARCHAR(50)   NOT NULL,
        climate_zone         VARCHAR(20)    NOT NULL,
        customers            BIGINT         NOT NULL,
        bills                BIGINT         NOT NULL,
        total_kwh            BIGINT         NOT NULL,
        avg_kwh_per_bill     DECIMAL(14,2)  NOT NULL,
        stddev_kwh_per_bill  DECIMAL(16,2)  NULL,
        median_kwh_per_bill  DECIMAL(14,2)  NOT NULL,
        max_kwh_per_bill     BIGINT         NOT NULL,
        total_billed         BIGINT         NOT NULL,
        unpaid_amount        BIGINT         NOT NULL,
        CONSTRAINT PK_analytics_region PRIMARY KEY CLUSTERED (region_id)
    );
END
GO

-- Seasonal curve per climate zone (residential customers, 30-day kWh).
IF OBJECT_ID(N'dbo.analytics_zone_monthly', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analytics_zone_monthly (
        climate_zone  VARCHAR(20)    NOT NULL,
        jalali_year   SMALLINT       NOT NULL,
        jalali_month  TINYINT        NOT NULL,
        bills         BIGINT         NOT NULL,
        avg_kwh_30d   DECIMAL(10,2)  NOT NULL,
        CONSTRAINT PK_analytics_zone_monthly PRIMARY KEY CLUSTERED (climate_zone, jalali_year, jalali_month)
    );
END
GO

-- The 100 highest-consuming customers over the whole period.
IF OBJECT_ID(N'dbo.analytics_top_customers', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analytics_top_customers (
        rank_no          INT            NOT NULL,
        customer_id      BIGINT         NOT NULL,
        category_code    VARCHAR(20)    NOT NULL,
        region_id        INT            NOT NULL,
        total_kwh        BIGINT         NOT NULL,
        avg_monthly_kwh  DECIMAL(16,2)  NOT NULL,
        total_billed     BIGINT         NOT NULL,
        CONSTRAINT PK_analytics_top_customers PRIMARY KEY CLUSTERED (rank_no)
    );
END
GO

-- Distribution of residential 30-day consumption: buckets of 50 kWh, the last one (1000+) open-ended.
IF OBJECT_ID(N'dbo.analytics_distribution', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analytics_distribution (
        bucket_start  INT     NOT NULL,
        bucket_end    INT     NULL,
        bills         BIGINT  NOT NULL,
        CONSTRAINT PK_analytics_distribution PRIMARY KEY CLUSTERED (bucket_start)
    );
END
GO

-- Unpaid bills by how long past the due date they are (as of the snapshot date), and the biggest debtors.
IF OBJECT_ID(N'dbo.analytics_unpaid_aging', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analytics_unpaid_aging (
        bucket_order  TINYINT      NOT NULL,
        bucket        VARCHAR(20)  NOT NULL,
        bills         BIGINT       NOT NULL,
        amount        BIGINT       NOT NULL,
        CONSTRAINT PK_analytics_unpaid_aging PRIMARY KEY CLUSTERED (bucket_order)
    );
END
GO

IF OBJECT_ID(N'dbo.analytics_top_debtors', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analytics_top_debtors (
        rank_no          INT          NOT NULL,
        customer_id      BIGINT       NOT NULL,
        category_code    VARCHAR(20)  NOT NULL,
        overdue_bills    BIGINT       NOT NULL,
        overdue_amount   BIGINT       NOT NULL,
        oldest_due_date  DATE         NOT NULL,
        CONSTRAINT PK_analytics_top_debtors PRIMARY KEY CLUSTERED (rank_no)
    );
END
GO

-- Unusual consumption found by the detector. rule: ZERO, SPIKE (bill level) or LEVEL_UP / LEVEL_DOWN (customer level;
-- the customer's last three bills are listed as evidence). expected_kwh is what the customer would normally have used that
-- month (their own level, adjusted for season and peers); score is a robust z-score. FLOAT avoids overflow on extreme scores.
IF OBJECT_ID(N'dbo.analytics_anomalies', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analytics_anomalies (
        customer_id      BIGINT         NOT NULL,
        jalali_year      SMALLINT       NOT NULL,
        jalali_month     TINYINT        NOT NULL,
        [rule]             VARCHAR(12)    NOT NULL,
        consumption_kwh  BIGINT         NOT NULL,
        expected_kwh     DECIMAL(16,1)  NOT NULL,
        deviation_ratio  FLOAT          NOT NULL,
        score            FLOAT          NOT NULL,
        CONSTRAINT PK_analytics_anomalies PRIMARY KEY CLUSTERED (customer_id, jalali_year, jalali_month, [rule])
    );
END
GO

-- How well the detector did against the anomalies injected by the data generator (only when the Parquet files carry the truth).
-- kind RULE: of the units a rule flagged, how many were really anomalous (precision).
-- kind INJECTED: of the injected units of a type, how many were flagged (recall).
IF OBJECT_ID(N'dbo.analytics_anomaly_eval', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analytics_anomaly_eval (
        kind     VARCHAR(10)   NOT NULL,
        name     VARCHAR(20)   NOT NULL,
        unit     VARCHAR(10)   NOT NULL,
        total    BIGINT        NOT NULL,
        matched  BIGINT        NOT NULL,
        pct      DECIMAL(7,2)  NULL,
        CONSTRAINT PK_analytics_anomaly_eval PRIMARY KEY CLUSTERED (kind, name)
    );
END
GO
