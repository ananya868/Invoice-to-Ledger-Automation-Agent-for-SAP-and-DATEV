"""Runs one invoice (XML or PDF) through the pipeline end to end and prints
the resulting state. Usage: python scripts/run_pipeline.py data/incoming/INV-900001.xml"""

import argparse
import json

from app.db import SessionLocal
from app.graph.build import build_graph


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source_path")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        graph = build_graph(db)
        final_state = graph.invoke({"source_path": args.source_path})
        db.commit()

        summary = {
            k: v
            for k, v in final_state.items()
            if k in (
                "invoice_id",
                "vendor_id",
                "po_id",
                "match_status",
                "exception_codes",
                "gl_account",
                "cost_center",
                "approval_status",
                "posting_reference",
                "final_status",
            )
        }
        print(json.dumps(summary, indent=2))
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    main()
