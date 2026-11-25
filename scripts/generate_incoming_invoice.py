"""
Simulates one new invoice arriving for an existing vendor: creates a fresh,
fully-matching PO + goods receipt in the DB (so the pipeline has something real
to match against), then writes the invoice itself as an XML file under
data/incoming/, WITHOUT inserting an Invoice row. The Phase 1 pipeline is
responsible for reading that file and creating the Invoice/InvoiceLine rows.
"""

import argparse
import datetime
import random
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Vendor
from data_generator.generator import make_clean_po_and_gr
from data_generator.xml_export import invoice_to_xml

INCOMING_DIR = Path(__file__).resolve().parent.parent / "data" / "incoming"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--po-counter", type=int, default=random.randint(100000, 999999))
    args = parser.parse_args()

    db = SessionLocal()
    try:
        vendor = db.execute(select(Vendor).order_by(Vendor.legal_name)).scalars().first()
        if vendor is None:
            raise SystemExit("No vendors found. Run scripts/seed.py first.")

        po, po_lines, gr = make_clean_po_and_gr(db, vendor, po_counter=args.po_counter)
        db.commit()

        invoice_number = f"INV-{args.po_counter:06d}"
        invoice_date = gr.gr_date + datetime.timedelta(days=random.randint(1, 5))

        xml_content = invoice_to_xml(
            invoice_number=invoice_number,
            invoice_date=invoice_date,
            vendor=vendor,
            po=po,
            po_lines=po_lines,
            payment_terms="30 Tage netto, 2% Skonto bei Zahlung innerhalb 10 Tagen",
            skonto_percent=Decimal("2.00"),
            skonto_days=10,
        )

        INCOMING_DIR.mkdir(parents=True, exist_ok=True)
        out_path = INCOMING_DIR / f"{invoice_number}.xml"
        out_path.write_text(xml_content, encoding="utf-8")

        print(f"Wrote {out_path} (vendor={vendor.legal_name}, PO={po.po_number})")
    finally:
        db.close()


if __name__ == "__main__":
    main()
