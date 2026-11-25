"""Phase 4b: bounded worker pool for concurrent invoice processing.

Design choice: the HTTP boundary is async (FastAPI handles many simultaneous
in-flight requests without blocking), but each invoice's actual pipeline run
is dispatched to a bounded ThreadPoolExecutor and uses the existing,
synchronous SQLAlchemy pipeline code unchanged. Rewriting the rules engine to
asyncio would touch every node and every rule module (already proven correct
at 99.97% accuracy on the 10k-invoice benchmark) for a proportionally small
gain - the actual bottleneck (LLM HTTP calls, DB queries) is I/O-bound, and
Python threads release the GIL during I/O, so a thread pool achieves real
concurrency here without that risk. This is what "decouples ingestion rate
from processing rate" (see CLAUDE.md) means in practice: the executor's
bounded size caps how many invoices process at once regardless of how many
arrive at once, and the queue depth is exactly what Locust load testing will
exercise in the next step.

Each worker gets its own DB session for the lifetime of one invoice - never
shared across workers or across invoices, so there's no cross-thread session
state to worry about (a real risk with SQLAlchemy sessions, which are not
thread-safe)."""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.db import SessionLocal
from app.graph.build import build_graph

_executor: ThreadPoolExecutor | None = None


def get_executor() -> ThreadPoolExecutor:
    global _executor
    if _executor is None:
        _executor = ThreadPoolExecutor(max_workers=settings.worker_pool_size, thread_name_prefix="invoice-worker")
    return _executor


def shutdown_executor() -> None:
    global _executor
    if _executor is not None:
        _executor.shutdown(wait=True)
        _executor = None


@dataclass
class ProcessingResult:
    source_path: str
    success: bool
    state: dict = field(default_factory=dict)
    error: str | None = None
    wall_seconds: float = 0.0


def _process_one(source_path: str) -> ProcessingResult:
    """Runs synchronously inside a worker thread - its own session, own
    transaction, own commit/rollback. This is the function every worker
    thread actually executes; nothing here is shared with other workers."""
    start = time.monotonic()
    db = SessionLocal()
    try:
        graph = build_graph(db)
        final_state = graph.invoke({"source_path": source_path})
        db.commit()
        return ProcessingResult(source_path, success=True, state=final_state, wall_seconds=time.monotonic() - start)
    except IntegrityError as exc:
        # A real concurrency conflict (e.g. two workers racing the same
        # vendor+invoice_number past the advisory lock boundary in an
        # unexpected way, or any other DB invariant) - graceful failure, not
        # a crash and not data loss: the caller sees success=False and the
        # invoice can be retried, exactly as CLAUDE.md requires for a
        # finance system under load.
        db.rollback()
        return ProcessingResult(source_path, success=False, error=f"IntegrityError: {exc}", wall_seconds=time.monotonic() - start)
    except Exception as exc:
        db.rollback()
        return ProcessingResult(source_path, success=False, error=f"{type(exc).__name__}: {exc}", wall_seconds=time.monotonic() - start)
    finally:
        db.close()


async def process_invoice_concurrently(source_path: str) -> ProcessingResult:
    """Awaitable entry point for the FastAPI endpoint - submits the actual
    work to the bounded thread pool and awaits its result without blocking
    the event loop, so many of these can be in flight at once."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(get_executor(), _process_one, source_path)
