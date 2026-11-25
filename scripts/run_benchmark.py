"""
Runs a labeled benchmark file (full 10k corpus, or a stratified subset from
sample_benchmark_subset.py) through the real pipeline against the real dev
Postgres DB, grading each invoice against its ground truth. Writes one row
per invoice to a results CSV (correctness + LLM tokens/cost/latency for that
invoice) as it goes - safe to inspect mid-run, and if the run is interrupted
the partial file is still usable. Prints only an aggregate summary at the
end, not per-invoice detail, to keep this cheap to run repeatedly.

Processes invoices in invoice_number order (not shuffled) - some scenarios
(amount_outlier_vs_history, GL-coding's LLM-few-shot path) depend on this
vendor's earlier invoices already being posted, which only holds if the
corpus is walked in the order it was generated.

Usage:
  PYTHONPATH=. ia_env/Scripts/python.exe scripts/run_benchmark.py \
      --labels data/benchmark/subset_300.jsonl \
      --results data/benchmark/results_openai.csv \
      --run-label openai_gpt4o_mini

To pause: stop the process (Ctrl+C, or kill the background task) at any point -
the results CSV up to that point is already flushed to disk and safe to read.
To resume: re-run the exact same command with --resume added. Already-processed
invoice numbers are skipped and new results are appended, not overwritten.
"""

import argparse
import csv
import json
import time
import traceback
from pathlib import Path

from tqdm import tqdm

from app.db import SessionLocal
from app.graph.build import build_graph
from app.llm.observability import drain_calls

DEFAULT_LABELS = Path(__file__).resolve().parent.parent / "data" / "benchmark" / "labels.jsonl"

# Recycle the DB session every N invoices on a long run. Keeps SQLAlchemy's
# identity map bounded (10,000 invoices' worth of ORM objects in one session
# is real memory overhead) and is standard practice for long-running batch
# jobs - it also sidesteps a rare (~0.05% observed), hard-to-reproduce crash
# ("Query-invoked autoflush" error) that did not reproduce when the same
# invoice was replayed in a fresh session, consistent with session-state
# staleness rather than a bug in a specific invoice.
SESSION_RECYCLE_EVERY = 500

CSV_FIELDS = [
    "invoice_number",
    "scenario",
    "expect_match_status",
    "expect_codes",
    "actual_match_status",
    "actual_codes",
    "correct",
    "gl_coding_method",
    "posting_reference",
    "llm_call_count",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cost_usd",
    "llm_latency_seconds",
    "pipeline_wall_seconds",
    "error",
]


def _grade(row: dict, final_state: dict) -> tuple[str, set, bool]:
    actual_status = final_state.get("match_status") or final_state.get("final_status") or ""
    actual_codes = set(final_state.get("exception_codes", []))
    expected_codes = set(row["expect_codes"])
    correct = actual_status == row["expect_match_status"] and expected_codes.issubset(actual_codes)
    return actual_status, actual_codes, correct


def run_benchmark(
    labels_path: str, results_path: str, run_label: str, limit: int | None = None, resume: bool = False
) -> None:
    rows = [json.loads(l) for l in open(labels_path, encoding="utf-8")]
    rows.sort(key=lambda r: r["invoice_number"])
    if limit:
        rows = rows[:limit]

    Path(results_path).parent.mkdir(parents=True, exist_ok=True)

    db = SessionLocal()
    n_correct = 0
    n_crashed = 0
    total_cost = 0.0
    total_tokens = 0
    already_done: set[str] = set()

    results_file_exists = Path(results_path).exists()
    if resume and results_file_exists:
        with open(results_path, newline="", encoding="utf-8") as existing:
            for prior_row in csv.DictReader(existing):
                already_done.add(prior_row["invoice_number"])
                if prior_row["correct"] == "True":
                    n_correct += 1
                if prior_row["actual_match_status"] == "CRASHED":
                    n_crashed += 1
                total_cost += float(prior_row["cost_usd"] or 0)
                total_tokens += int(prior_row["total_tokens"] or 0)
        rows = [r for r in rows if r["invoice_number"] not in already_done]
        print(f"Resuming: {len(already_done)} invoices already done, {len(rows)} remaining")

    file_mode = "a" if (resume and results_file_exists) else "w"
    write_header = not (resume and results_file_exists)

    with open(results_path, file_mode, newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_FIELDS)
        if write_header:
            writer.writeheader()

        pbar = tqdm(rows, desc=f"benchmark [{run_label}]")
        n_seen = len(already_done)
        for row in pbar:
            n_seen += 1
            drain_calls()  # reset - only capture this invoice's LLM calls
            start = time.monotonic()
            error = ""
            gl_coding_method = ""
            posting_reference = ""

            try:
                graph = build_graph(db)
                final_state = graph.invoke({"source_path": row["file_path"]})
                db.commit()
                actual_status, actual_codes, correct = _grade(row, final_state)
                gl_coding_method = final_state.get("gl_coding_method") or ""
                posting_reference = final_state.get("posting_reference") or ""
            except Exception as first_exc:
                # A finance pipeline must not silently drop an invoice on a
                # transient/session-state error - retry once with a FRESH
                # session before giving up, since that's exactly the
                # condition under which the rare autoflush crash above did
                # not reproduce.
                db.rollback()
                db.close()
                db = SessionLocal()
                try:
                    graph = build_graph(db)
                    final_state = graph.invoke({"source_path": row["file_path"]})
                    db.commit()
                    actual_status, actual_codes, correct = _grade(row, final_state)
                    gl_coding_method = final_state.get("gl_coding_method") or ""
                    posting_reference = final_state.get("posting_reference") or ""
                    error = f"recovered after retry with fresh session; first attempt: {first_exc}"[:500]
                except Exception as retry_exc:
                    db.rollback()
                    actual_status, actual_codes, correct = "CRASHED", set(), False
                    error = (
                        f"first attempt: {type(first_exc).__name__}: {first_exc}\n"
                        f"retry attempt: {type(retry_exc).__name__}: {retry_exc}\n"
                        f"{traceback.format_exc()}"
                    )[:2000]
                    n_crashed += 1

            wall_seconds = time.monotonic() - start
            calls = drain_calls()
            prompt_tokens = sum(c.get("prompt_tokens") or 0 for c in calls)
            completion_tokens = sum(c.get("completion_tokens") or 0 for c in calls)
            call_total_tokens = sum(c.get("total_tokens") or 0 for c in calls)
            call_cost = sum(c.get("cost_usd") or 0 for c in calls)
            call_latency = sum(c.get("latency_seconds") or 0 for c in calls)

            if correct:
                n_correct += 1
            total_cost += call_cost
            total_tokens += call_total_tokens

            writer.writerow(
                {
                    "invoice_number": row["invoice_number"],
                    "scenario": row["scenario"],
                    "expect_match_status": row["expect_match_status"],
                    "expect_codes": "|".join(row["expect_codes"]),
                    "actual_match_status": actual_status,
                    "actual_codes": "|".join(sorted(actual_codes)),
                    "correct": correct,
                    "gl_coding_method": gl_coding_method,
                    "posting_reference": posting_reference,
                    "llm_call_count": len(calls),
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": call_total_tokens,
                    "cost_usd": round(call_cost, 6),
                    "llm_latency_seconds": round(call_latency, 3),
                    "pipeline_wall_seconds": round(wall_seconds, 3),
                    "error": error,
                }
            )
            csv_file.flush()
            pbar.set_postfix(acc=f"{n_correct}/{n_seen}", cost=f"${total_cost:.3f}")

            if n_seen % SESSION_RECYCLE_EVERY == 0:
                db.close()
                db = SessionLocal()

        pbar.close()

    db.close()

    n = len(rows) + len(already_done)
    print(f"\n=== {run_label} ===")
    print(f"{n_correct}/{n} correct ({100 * n_correct / n:.1f}%), {n_crashed} crashed")
    print(f"Total LLM tokens: {total_tokens:,}   Total cost: ${total_cost:.4f}")
    print(f"Results written to {results_path}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--labels", default=str(DEFAULT_LABELS))
    parser.add_argument("--results", required=True)
    parser.add_argument("--run-label", default="run")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Skip invoices already present in --results and append to it instead of overwriting. "
        "Safe to re-run this exact command after stopping the process at any point.",
    )
    args = parser.parse_args()

    run_benchmark(args.labels, args.results, args.run_label, args.limit, args.resume)


if __name__ == "__main__":
    main()
