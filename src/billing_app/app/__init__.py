"""Application layer for the two GUIs (Phases 6-7): no tkinter in here, so everything is unit-tested without a display.

``formatting``        Persian numbers, rial amounts, Jalali dates and the Persian names of statuses / zones / rules
``customer_service``  customer lookup, bill history, bill detail (re-computed with the billing engine), estimator
``admin_service``     reads the analytics_* tables (and the benchmark file) for the dashboard
``process``           runs a script (e.g. "refresh analytics") as a separate process and streams its output
"""
