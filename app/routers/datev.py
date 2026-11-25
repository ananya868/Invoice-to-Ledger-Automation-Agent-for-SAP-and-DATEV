from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Invoice
from app.services.posting import post_invoice

router = APIRouter(prefix="/datev", tags=["mock-datev"])


class BuchungsstapelRequest(BaseModel):
    invoice_id: str
    gl_account: str | None = None
    cost_center: str | None = None
    amount: float


class BuchungsstapelResponse(BaseModel):
    posting_reference: str
    status: str


@router.post("/buchungsstapel", response_model=BuchungsstapelResponse)
def create_buchungsstapel_entry(request: BuchungsstapelRequest, db: Session = Depends(get_db)) -> BuchungsstapelResponse:
    """Mock DATEV Buchungsstapel endpoint. Accepts and stores a posting call."""
    invoice = db.get(Invoice, request.invoice_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found")

    posting = post_invoice(
        db,
        invoice=invoice,
        target_system="DATEV",
        gl_account=request.gl_account,
        cost_center=request.cost_center,
        amount=request.amount,
    )

    db.commit()
    return BuchungsstapelResponse(posting_reference=posting.posting_reference, status="posted")
