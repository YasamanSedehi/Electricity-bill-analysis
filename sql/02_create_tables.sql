-- Electricity billing schema. Safe to run repeatedly: each table is only created if it is missing.
-- Amounts are in rial (BIGINT, no floating point). Dates are Gregorian DATE; the Jalali billing
-- month is stored separately (jalali_year / jalali_month) so analytics can group on plain integers.

-- ---------------------------------------------------------------- regions
-- One row per electricity area (منطقه برق). consumption_pattern_kwh is the monthly pattern (الگوی مصرف).
IF OBJECT_ID(N'dbo.regions', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.regions (
        region_id                INT            NOT NULL,
        province_fa              NVARCHAR(50)   NOT NULL,
        city_fa                  NVARCHAR(50)   NOT NULL,
        area_fa                  NVARCHAR(50)   NOT NULL,
        distribution_company_fa  NVARCHAR(100)  NOT NULL,
        climate_zone             VARCHAR(20)    NOT NULL,
        consumption_pattern_kwh  INT            NOT NULL,
        CONSTRAINT PK_regions PRIMARY KEY CLUSTERED (region_id),
        CONSTRAINT UQ_regions_area UNIQUE (province_fa, city_fa, area_fa),
        CONSTRAINT CK_regions_climate CHECK (climate_zone IN ('COLD', 'TEMPERATE', 'MODERATE_HUMID', 'HOT_DRY', 'HOT_HUMID')),
        CONSTRAINT CK_regions_pattern CHECK (consumption_pattern_kwh > 0)
    );
END
GO

-- ---------------------------------------------------------------- tariff_categories
-- Customer categories. tariff_code is the number printed on the bill (11010 = residential).
IF OBJECT_ID(N'dbo.tariff_categories', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.tariff_categories (
        category_code  VARCHAR(20)    NOT NULL,
        name_fa        NVARCHAR(50)   NOT NULL,
        name_en        VARCHAR(50)    NOT NULL,
        tariff_code    VARCHAR(10)    NULL,
        activity_fa    NVARCHAR(100)  NULL,
        CONSTRAINT PK_tariff_categories PRIMARY KEY CLUSTERED (category_code)
    );
END
GO

-- ---------------------------------------------------------------- tariff_tiers
-- Price blocks per category, on 30-day normalised consumption. to_kwh NULL = no upper limit.
-- 'source' records where a rate came from (see config/tariff.json).
IF OBJECT_ID(N'dbo.tariff_tiers', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.tariff_tiers (
        category_code  VARCHAR(20)  NOT NULL,
        tier_no        TINYINT      NOT NULL,
        from_kwh       INT          NOT NULL,
        to_kwh         INT          NULL,
        rate_rial      INT          NOT NULL,
        source         VARCHAR(12)  NOT NULL,
        CONSTRAINT PK_tariff_tiers PRIMARY KEY CLUSTERED (category_code, tier_no),
        CONSTRAINT FK_tariff_tiers_category FOREIGN KEY (category_code) REFERENCES dbo.tariff_categories (category_code),
        CONSTRAINT CK_tariff_tiers_range CHECK (from_kwh >= 0 AND (to_kwh IS NULL OR to_kwh > from_kwh)),
        CONSTRAINT CK_tariff_tiers_rate CHECK (rate_rial > 0),
        CONSTRAINT CK_tariff_tiers_source CHECK (source IN ('sample_bill', 'calibrated', 'placeholder', 'synthetic'))
    );
END
GO

-- ---------------------------------------------------------------- customers
IF OBJECT_ID(N'dbo.customers', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.customers (
        customer_id        BIGINT         NOT NULL,   -- 10 digits; what the customer types into the app
        full_name_fa       NVARCHAR(100)  NOT NULL,
        address_fa         NVARCHAR(250)  NOT NULL,
        region_id          INT            NOT NULL,
        category_code      VARCHAR(20)    NOT NULL,
        bill_identifier    VARCHAR(13)    NOT NULL,   -- شناسه قبض (synthetic, not the official check-digit scheme)
        phase              TINYINT        NOT NULL,   -- فاز
        amperage           SMALLINT       NOT NULL,   -- آمپر
        contract_power_kw  SMALLINT       NOT NULL,   -- قدرت قراردادی
        meter_type         VARCHAR(10)    NOT NULL,
        meter_serial       VARCHAR(20)    NOT NULL,
        install_date       DATE           NOT NULL,
        household_count    TINYINT        NULL,       -- تعداد خانوار
        CONSTRAINT PK_customers PRIMARY KEY CLUSTERED (customer_id),
        CONSTRAINT UQ_customers_bill_identifier UNIQUE (bill_identifier),
        CONSTRAINT FK_customers_region FOREIGN KEY (region_id) REFERENCES dbo.regions (region_id),
        CONSTRAINT FK_customers_category FOREIGN KEY (category_code) REFERENCES dbo.tariff_categories (category_code),
        CONSTRAINT CK_customers_id CHECK (customer_id BETWEEN 1000000000 AND 9999999999),
        CONSTRAINT CK_customers_phase CHECK (phase IN (1, 3)),
        CONSTRAINT CK_customers_amperage CHECK (amperage > 0),
        CONSTRAINT CK_customers_power CHECK (contract_power_kw > 0),
        CONSTRAINT CK_customers_meter CHECK (meter_type IN ('SMART', 'DIGITAL', 'ANALOG')),
        CONSTRAINT CK_customers_household CHECK (household_count IS NULL OR household_count > 0)
    );
END
GO

-- ---------------------------------------------------------------- bills
-- One row per customer per billing month. The table is clustered on (customer_id, jalali_year,
-- jalali_month), so "show this customer's history" is a single range scan. bill_id is supplied by the
-- generator (not IDENTITY) so SQL Server and the Parquet files agree on it.
-- The CHECK constraints enforce the billing rules, so a wrong row cannot be loaded silently.
IF OBJECT_ID(N'dbo.bills', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.bills (
        bill_id             BIGINT       NOT NULL,
        customer_id         BIGINT       NOT NULL,
        jalali_year         SMALLINT     NOT NULL,
        jalali_month        TINYINT      NOT NULL,
        period_start        DATE         NOT NULL,   -- previous reading date
        period_end          DATE         NOT NULL,   -- current reading date
        period_days         SMALLINT     NOT NULL,
        reading_type        VARCHAR(10)  NOT NULL,   -- ACTUAL or ESTIMATED (برآوردی)
        previous_reading    INT          NOT NULL,
        current_reading     INT          NOT NULL,
        consumption_kwh     INT          NOT NULL,
        normalized_kwh_30   INT          NOT NULL,   -- consumption scaled to 30 days; tiers apply to this
        consumption_charge  BIGINT       NOT NULL,   -- مبلغ مصرف
        subscription_fee    BIGINT       NOT NULL,   -- آبونمان
        fuel_cost           BIGINT       NOT NULL,   -- هزینه سوخت نیروگاهی
        vat                 BIGINT       NOT NULL,   -- مالیات بر ارزش افزوده
        levy                BIGINT       NOT NULL,   -- عوارض برق
        insurance           BIGINT       NOT NULL,   -- مبلغ بیمه
        taxes_and_fees      BIGINT       NOT NULL,   -- subscription + fuel + vat + levy + insurance
        total_amount        BIGINT       NOT NULL,   -- جمع دوره
        previous_credit     BIGINT       NOT NULL CONSTRAINT DF_bills_previous_credit DEFAULT 0,  -- بستانکاری قبلی
        payable_amount      BIGINT       NOT NULL,   -- مبلغ قابل پرداخت (multiple of 1,000)
        rounding_remainder  SMALLINT     NOT NULL,   -- کسر هزار ریال
        payment_status      VARCHAR(14)  NOT NULL,
        payment_identifier  VARCHAR(13)  NULL,       -- شناسه پرداخت (NULL when nothing is payable)
        due_date            DATE         NOT NULL,   -- مهلت پرداخت
        payment_date        DATE         NULL,
        CONSTRAINT PK_bills PRIMARY KEY NONCLUSTERED (bill_id),
        CONSTRAINT UQ_bills_customer_period UNIQUE CLUSTERED (customer_id, jalali_year, jalali_month),
        CONSTRAINT FK_bills_customer FOREIGN KEY (customer_id) REFERENCES dbo.customers (customer_id),
        CONSTRAINT CK_bills_month CHECK (jalali_month BETWEEN 1 AND 12 AND jalali_year BETWEEN 1300 AND 1500),
        CONSTRAINT CK_bills_period CHECK (period_end > period_start AND period_days BETWEEN 1 AND 366 AND period_days = DATEDIFF(DAY, period_start, period_end)),
        CONSTRAINT CK_bills_reading_type CHECK (reading_type IN ('ACTUAL', 'ESTIMATED')),
        CONSTRAINT CK_bills_readings CHECK (previous_reading >= 0 AND current_reading >= previous_reading AND consumption_kwh = current_reading - previous_reading),
        CONSTRAINT CK_bills_normalized CHECK (normalized_kwh_30 >= 0),
        CONSTRAINT CK_bills_amounts CHECK (consumption_charge >= 0 AND subscription_fee >= 0 AND fuel_cost >= 0 AND vat >= 0 AND levy >= 0 AND insurance >= 0 AND previous_credit >= 0),
        CONSTRAINT CK_bills_taxes CHECK (taxes_and_fees = subscription_fee + fuel_cost + vat + levy + insurance),
        CONSTRAINT CK_bills_total CHECK (total_amount = consumption_charge + taxes_and_fees),
        CONSTRAINT CK_bills_payable CHECK (payable_amount >= 0 AND payable_amount % 1000 = 0 AND payable_amount <= total_amount),
        CONSTRAINT CK_bills_remainder CHECK (rounding_remainder BETWEEN 0 AND 999),
        CONSTRAINT CK_bills_settlement CHECK (
            (total_amount - previous_credit > 0 AND payable_amount + rounding_remainder = total_amount - previous_credit)
            OR (total_amount - previous_credit <= 0 AND payable_amount = 0 AND rounding_remainder = 0)),
        CONSTRAINT CK_bills_status CHECK (payment_status IN ('PAID_ON_TIME', 'PAID_LATE', 'UNPAID', 'SETTLED')),
        CONSTRAINT CK_bills_payment CHECK (
            (payment_status = 'SETTLED' AND payable_amount = 0 AND payment_date IS NULL)
            OR (payment_status = 'UNPAID' AND payable_amount > 0 AND payment_date IS NULL)
            OR (payment_status = 'PAID_ON_TIME' AND payable_amount > 0 AND payment_date IS NOT NULL AND payment_date <= due_date)
            OR (payment_status = 'PAID_LATE' AND payable_amount > 0 AND payment_date IS NOT NULL AND payment_date > due_date)),
        CONSTRAINT CK_bills_payment_identifier CHECK (
            (payable_amount = 0 AND payment_identifier IS NULL) OR (payable_amount > 0 AND payment_identifier IS NOT NULL)),
        CONSTRAINT CK_bills_dates CHECK (due_date >= period_end AND (payment_date IS NULL OR payment_date >= period_end))
    );
END
GO
