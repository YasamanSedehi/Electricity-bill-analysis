-- Secondary indexes. Safe to run repeatedly. (Phase 3 loads data first and rebuilds these afterwards for speed.)
-- The clustered index on bills (customer_id, jalali_year, jalali_month) already serves the customer lookup.

-- Foreign-key helpers.
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_customers_region' AND object_id = OBJECT_ID(N'dbo.customers'))
    CREATE NONCLUSTERED INDEX IX_customers_region ON dbo.customers (region_id);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_customers_category' AND object_id = OBJECT_ID(N'dbo.customers'))
    CREATE NONCLUSTERED INDEX IX_customers_category ON dbo.customers (category_code);
GO

-- "Unpaid bills" and overdue-bill queries.
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_bills_status_due' AND object_id = OBJECT_ID(N'dbo.bills'))
    CREATE NONCLUSTERED INDEX IX_bills_status_due ON dbo.bills (payment_status, due_date) INCLUDE (payable_amount);
GO

-- Monthly totals across all customers (consistency checks against the Spark results).
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_bills_period' AND object_id = OBJECT_ID(N'dbo.bills'))
    CREATE NONCLUSTERED INDEX IX_bills_period ON dbo.bills (jalali_year, jalali_month) INCLUDE (consumption_kwh, total_amount);
GO
