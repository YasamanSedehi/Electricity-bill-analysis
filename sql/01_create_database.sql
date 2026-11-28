-- Creates the database if it does not exist yet.
-- Run on the master database. {{DB_NAME}} is replaced by scripts/setup_db.py (name validated first).
IF DB_ID(N'{{DB_NAME}}') IS NULL
BEGIN
    CREATE DATABASE [{{DB_NAME}}];
END
GO

-- SIMPLE recovery keeps the transaction log small during the 1.2 million row bulk load.
ALTER DATABASE [{{DB_NAME}}] SET RECOVERY SIMPLE;
GO
