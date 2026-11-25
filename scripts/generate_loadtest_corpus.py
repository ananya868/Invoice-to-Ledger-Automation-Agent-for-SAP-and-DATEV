"""Generates a dedicated pool of invoices for Locust load testing - separate
from the 10k correctness-benchmark corpus (already fully consumed processing
it once already breaks re-use for a fresh throughput test) and from
manual/scenario test data. Mostly clean invoices (since the point here is
throughput/latency under load, not re-proving exception-detection accuracy),
with a modest slice of exceptions so the explain-node LLM path also gets
exercised under concurrency."""

from pathlib import Path

from app.db import SessionLocal
import data_generator.benchmark_generator as bg

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "data" / "loadtest" / "invoices"
LABELS_PATH = Path(__file__).resolve().parent.parent / "data" / "loadtest" / "labels.jsonl"


def main() -> None:
    bg.SEQ_OFFSET = 200_000_000
    bg.OUTPUT_DIR = OUTPUT_DIR
    bg.LABELS_PATH = LABELS_PATH
    bg.N_GENERAL_VENDORS = 60
    bg.N_BLOCKED_VENDORS = 2
    bg.N_UNDER_REVIEW_VENDORS = 2
    bg.N_NEW_VENDORS = 5
    bg.N_EU_NON_DE_VENDORS = 5
    bg.N_NON_EU_VENDORS = 3

    total = 500
    bg.SCENARIO_COUNTS = {k: 0 for k in bg.SCENARIO_COUNTS}
    bg.SCENARIO_COUNTS["clean_auto_approved"] = 350
    bg.SCENARIO_COUNTS["clean_pending_approval"] = 50
    bg.SCENARIO_COUNTS["hold_no_gr"] = 20
    bg.SCENARIO_COUNTS["price_variance"] = 20
    bg.SCENARIO_COUNTS["no_matching_po"] = 15
    bg.SCENARIO_COUNTS["duplicate_invoice_number"] = 15
    bg.SCENARIO_COUNTS["vendor_blocked"] = 10
    bg.SCENARIO_COUNTS["invalid_vat_rate"] = 10
    bg.SCENARIO_COUNTS["missing_mandatory_field"] = 10
    assert sum(bg.SCENARIO_COUNTS.values()) == total, sum(bg.SCENARIO_COUNTS.values())

    db = SessionLocal()
    try:
        bg.generate_corpus(db)
    finally:
        db.close()


if __name__ == "__main__":
    main()
