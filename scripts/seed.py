"""Seeds the DB with Phase 0 synthetic data: 50 clean invoices with matching POs/GRs."""

from app.db import SessionLocal
from data_generator.generator import generate_clean_dataset


def main() -> None:
    db = SessionLocal()
    try:
        invoices = generate_clean_dataset(db, n_vendors=10, n_invoices=50)
        print(f"Seeded {len(invoices)} clean invoices with matching POs/GRs.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
