"""Phase 8: start the application.

    python scripts/run_app.py                   # the start window (customer + admin buttons and a status panel)
    python scripts/run_app.py customer          # straight to the customer window
    python scripts/run_app.py customer --bill-id 1234567890123      (also --id, --payment-id, --meter, --name)
    python scripts/run_app.py admin             # straight to the admin dashboard
"""
import _bootstrap  # noqa: F401

import argparse
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("window", nargs="?", choices=("launcher", "customer", "admin"), default="launcher")
    parser.add_argument("--id", type=int, help="customer window: customer ID")
    parser.add_argument("--bill-id", default="", help="customer window: bill identifier")
    parser.add_argument("--payment-id", default="", help="customer window: payment identifier")
    parser.add_argument("--meter", default="", help="customer window: meter serial")
    parser.add_argument("--name", default="", help="customer window: name")
    args = parser.parse_args()

    from billing_app.gui.launcher import main as run, query_from_args

    return run(args.window, query=query_from_args(args.id, args.bill_id, args.payment_id, args.meter, args.name))


if __name__ == "__main__":
    sys.exit(main())
