# Offline Electricity Billing & Big Data Analytics

## Project layout

```
config/        settings.toml, tariff.json (rates and fees), regions.json (31 provinces), datagen.toml (data generator); settings.local.toml = your overrides
sql/           01 create database, 02 tables + constraints, 03 indexes, 04 analytics result tables, 90 drop tables
src/billing_app/
  config.py    settings loader
  utils/       env checks, smoke-test reporting, steps.py (final-check runner)
  db/          connection helpers, SQL script runner (schema.py), seeder (seed.py), row builders (rows.py), bulk loader (loader.py)
  spark/       SparkSession factory, analytics_spark.py (the PySpark analyses)
  gui/         rtl.py, fonts.py; theme.py, widgets.py (RTL widgets), charts.py + figures.py (Matplotlib), customer_app.py,
               admin_app.py, launcher.py
  app/         Tk-free application layer: formatting.py (Persian numbers/dates), customer_service.py, admin_service.py,
               health.py, process.py (background jobs)
  benchmark/   results.py (statistics), tasks.py (pandas + Spark), measure.py, orchestrator.py, chart.py
  domain/      billing.py (the calculator), tariff.py, jalali.py (calendar), regions.py
  analytics/   shared spec, pandas reference engine, SQL store, engine comparison
  datagen/     params, customers, consumption model, calendar, vectorised billing, payments, validate, Parquet export
scripts/       setup_db.py, check_db_schema.py, generate_data.py, run_analytics.py,
               run_benchmark.py, run_app.py, customer_app.py, admin_app.py
assets/fonts/  Vazirmatn font files
vendor/        winutils + JDBC jar
```

## Installation

Install once: 
- **Python 3.14** 
- **JDK 17 or 21** (e.g. Eclipse Temurin, tick *Set JAVA_HOME*),
- **SQL Server Express**
- **Microsoft ODBC Driver 18 for SQL Server**, and optionally **SSMS**.

```powershell
cd path\of\project
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Also download
- **Vazirmatn** font: copy the *static* `Vazirmatn-Regular.ttf` and `Vazirmatn-Bold.ttf` into `assets/fonts/`.
- **winutils** (Windows only): run `python scripts/smoke_00_environment.py`; it prints which Hadoop version your PySpark bundles.
  Download the matching (or closest) folder from the `cdarlint/winutils` GitHub repository and copy its `bin` folder to `vendor/hadoop/bin/`.

## Running the project
- **python scripts\generate_data.py**: for generating synthetic data if not available
- **python scripts\run_benchmark.py --quick**: for checking sparks and pandas
- **python scripts\costumer_app.py**: for direct access to costumer service
- **python scripts\admin_app.py**: for direct access to admin dashboard
- **python scripts\run_app.py**: the main app, including both admin and costumer app