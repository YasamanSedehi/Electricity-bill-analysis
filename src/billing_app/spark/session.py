"""SparkSession factory configured for a single offline machine."""
from __future__ import annotations

from typing import Any

from billing_app.config import Settings, get_settings
from billing_app.utils import env


def get_spark(
    settings: Settings | None = None,
    app_name: str | None = None,
    jdbc: bool = False,
    extra_conf: dict[str, str] | None = None,
):
    """Create (or reuse) a local SparkSession.

    Offline-safe choices:
    - driver host / bind address pinned to 127.0.0.1 (no DNS or network needed)
    - few shuffle partitions (Spark's default of 200 is slow on one machine)
    - warehouse directory inside the project's data folder
    ``jdbc=True`` adds the vendored mssql-jdbc jar to the classpath.
    """
    settings = settings or get_settings()
    env.prepare_environment(settings)

    from pyspark.sql import SparkSession  # imported late so env vars are set first

    cfg = settings.require("spark")
    warehouse = settings.path("paths.data_dir") / "spark-warehouse"
    builder = (
        SparkSession.builder.master(cfg["master"])
        .appName(app_name or cfg["app_name"])
        .config("spark.driver.memory", cfg["driver_memory"])
        .config("spark.driver.host", cfg["local_ip"])
        .config("spark.driver.bindAddress", cfg["local_ip"])
        .config("spark.sql.shuffle.partitions", str(cfg["shuffle_partitions"]))
        .config("spark.sql.warehouse.dir", warehouse.as_uri())
        .config("spark.sql.execution.arrow.pyspark.enabled", "true")
        .config("spark.ui.enabled", str(bool(cfg["ui_enabled"])).lower())
        .config("spark.ui.port", str(cfg["ui_port"]))
        .config("spark.ui.showConsoleProgress", "false")
    )

    if jdbc:
        jar = env.jdbc_jar(settings)
        if jar is None:
            raise FileNotFoundError(
                "mssql-jdbc jar not found. Copy mssql-jdbc-<version>.jre11.jar into the vendor/ folder "
                f"(pattern: {settings.get('sqlserver.jdbc.jar_glob')})."
            )
        builder = builder.config("spark.jars", jar.as_uri()).config("spark.driver.extraClassPath", str(jar))

    for key, value in (extra_conf or {}).items():
        builder = builder.config(key, value)

    spark = builder.getOrCreate()
    spark.sparkContext.setLogLevel("WARN")
    return spark


def describe_session(spark) -> dict[str, Any]:
    """Facts worth printing after startup."""
    sc = spark.sparkContext
    return {
        "spark_version": spark.version,
        "master": sc.master,
        "default_parallelism": sc.defaultParallelism,
        "shuffle_partitions": spark.conf.get("spark.sql.shuffle.partitions"),
        "ui_url": sc.uiWebUrl,
        "java_version": sc._jvm.System.getProperty("java.version"),
    }


def stop_spark(spark) -> None:
    if spark is not None:
        spark.stop()
