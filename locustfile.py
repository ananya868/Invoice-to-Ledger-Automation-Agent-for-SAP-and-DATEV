"""Phase 4b load test: fires concurrent invoice submissions at
POST /invoices/submit and lets Locust report throughput, latency percentiles,
and failure rate. Each simulated user pulls the next never-yet-submitted file
from a shared pool (thread-safe) so results reflect genuine new-invoice
processing, not duplicate-detection short-circuiting most of the batch.

Run (headless, prints/saves stats): see scripts/run_loadtest.sh for the
exact invocation this project uses."""

import itertools
import threading
from pathlib import Path

from locust import HttpUser, between, task

POOL_DIR = Path(__file__).resolve().parent / "data" / "loadtest" / "invoices"
_files = sorted(POOL_DIR.glob("*.xml"))
if not _files:
    raise SystemExit(f"No invoice files found in {POOL_DIR} - run scripts/generate_loadtest_corpus.py first")

_file_cycle = itertools.cycle(_files)  # wraps around if a run outlasts the pool
_lock = threading.Lock()


def _next_file() -> Path:
    with _lock:
        return next(_file_cycle)


class InvoiceSubmitter(HttpUser):
    wait_time = between(0.1, 0.5)  # small think-time between an arriving invoice and the next

    @task
    def submit_invoice(self):
        path = _next_file()
        with open(path, "rb") as f:
            content = f.read()
        self.client.post(
            "/invoices/submit",
            files={"file": (path.name, content, "text/xml")},
            name="/invoices/submit",
        )
