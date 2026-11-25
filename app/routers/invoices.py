"""Real ingestion endpoint (Phase 4b): accepts an uploaded invoice file (XML
or PDF), writes it to disk, and processes it through the worker pool. This is
what Locust load-tests in the next step - many concurrent POSTs, each
awaiting its own pipeline result, with the worker pool's bounded thread count
deciding how many actually run at once regardless of how many arrive at
once."""

import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile

from app.config import settings
from app.worker_pool import process_invoice_concurrently

router = APIRouter(prefix="/invoices", tags=["ingestion"])

ALLOWED_EXTENSIONS = {".xml", ".pdf"}


@router.post("/submit")
async def submit_invoice(file: UploadFile) -> dict:
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Unsupported file type '{suffix}'. Expected .xml or .pdf")

    upload_dir = Path(settings.incoming_upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)
    dest_path = upload_dir / f"{uuid.uuid4().hex}{suffix}"

    contents = await file.read()
    dest_path.write_bytes(contents)

    result = await process_invoice_concurrently(str(dest_path))

    if not result.success:
        raise HTTPException(status_code=422, detail=f"Processing failed: {result.error}")

    return {
        "invoice_id": result.state.get("invoice_id"),
        "match_status": result.state.get("match_status"),
        "final_status": result.state.get("final_status"),
        "exception_codes": result.state.get("exception_codes", []),
        "posting_reference": result.state.get("posting_reference"),
        "processing_seconds": round(result.wall_seconds, 3),
    }
