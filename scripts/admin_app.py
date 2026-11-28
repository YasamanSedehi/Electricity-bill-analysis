"""Phase 7: the admin dashboard.   python scripts/admin_app.py"""
import _bootstrap  # noqa: F401

import sys

from billing_app.gui.launcher import main

if __name__ == "__main__":
    sys.exit(main("admin"))
