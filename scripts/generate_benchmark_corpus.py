"""Generates the labeled 10,000-invoice benchmark corpus (Phase 4a).
No LLM calls - pure data generation. Writes data/benchmark/invoices/*.xml
and data/benchmark/labels.jsonl. Re-running against the same database will
collide on PO/GR numbers (fixed sequence range) - start from a fresh
database, or bump SEQ_OFFSET in data_generator/benchmark_generator.py first."""

from app.db import SessionLocal
from data_generator.benchmark_generator import generate_corpus


def main() -> None:
    db = SessionLocal()
    try:
        generate_corpus(db)
    finally:
        db.close()


if __name__ == "__main__":
    main()
