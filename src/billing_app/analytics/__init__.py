"""Analytics (Phase 4): the same analyses implemented twice, with PySpark and with pandas.

``spec``             table layouts, thresholds and the helpers both engines share
``reference_pandas`` pandas implementation (the reference the Spark results are checked against)
``store``            replaces the analytics_* tables in SQL Server with a result
The Spark implementation lives in ``billing_app.spark.analytics_spark``.
"""
