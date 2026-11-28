"""Phase 6: the customer window.

    python scripts/customer_app.py                          # empty form: type your details
    python scripts/customer_app.py --bill-id 1234567890123  # open straight on a bill identifier
    python scripts/customer_app.py --name "رضا احمدی"       # a name (a list appears if several people share it)
    python scripts/customer_app.py --id 1234567890          # a customer ID
Also: --payment-id and --meter. Several options together must all belong to the same customer.
"""
import _bootstrap  # noqa: F401

import argparse
import sys

from billing_app.gui.launcher import main, query_from_args

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--id", type=int, help="customer ID (10 digits)")
    parser.add_argument("--bill-id", default="", help="bill identifier (شناسه قبض)")
    parser.add_argument("--payment-id", default="", help="payment identifier (شناسه پرداخت)")
    parser.add_argument("--meter", default="", help="meter serial number")
    parser.add_argument("--name", default="", help="customer name")
    args = parser.parse_args()
    sys.exit(main("customer", query=query_from_args(args.id, args.bill_id, args.payment_id, args.meter, args.name)))
