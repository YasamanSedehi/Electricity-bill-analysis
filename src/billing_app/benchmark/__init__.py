"""Phase 5: pandas vs Spark benchmark.

``results``  data model, statistics (warm median, crossover size, memory projection), JSON / CSV files
``tasks``    the five tasks, each implemented for pandas and for Spark
``measure``  repeat-timing and process-tree memory sampling
``chart``    the benchmark figure (Persian labels), used by the script and by the admin dashboard
The scripts that drive it: scripts/run_benchmark.py (orchestrator) and scripts/_benchmark_worker.py (one engine, one dataset).
"""
