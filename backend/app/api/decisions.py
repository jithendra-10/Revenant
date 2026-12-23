"""Decision Receipts API + SSE streaming (spec sections 18, 28).

Streaming is simplified for P0: the receipt is generated synchronously
during pipeline diagnosis (LLM latency is small relative to the demo), and
this endpoint replays its narrative as a token stream for the typewriter
effect described in the UI spec, rather than proxying a live token stream
from the LLM provider.
"""
import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.serializers import receipt_to_dict
from app.db.repositories import get_case, get_receipt
from app.db.session import get_db
from app.domain.enums import ReceiptStatus

router = APIRouter(prefix="/decisions", tags=["decisions"])


def _get_receipt_or_404(db: Session, receipt_id: str):
    receipt = get_receipt(db, receipt_id)
    if not receipt:
        raise HTTPException(
            status_code=404, detail={"error": {"code": "RECEIPT_NOT_FOUND", "message": f"No receipt {receipt_id}"}}
        )
    return receipt


@router.get("/{receipt_id}")
def get_decision(receipt_id: str, db: Session = Depends(get_db)):
    receipt = _get_receipt_or_404(db, receipt_id)
    return {"data": receipt_to_dict(receipt, get_case(db, receipt.case_id).currency)}


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@router.get("/{receipt_id}/stream")
async def stream_decision(receipt_id: str, db: Session = Depends(get_db)):
    receipt = _get_receipt_or_404(db, receipt_id)
    receipt_payload = receipt_to_dict(receipt, get_case(db, receipt.case_id).currency)

    async def event_stream():
        yield _sse("start", {"case_id": receipt.case_id, "receipt_id": receipt.id})

        if receipt.status == ReceiptStatus.GENERATION_FAILED.value:
            yield _sse("fallback", {"reason": receipt.failure_reason or "LLM_UNAVAILABLE"})
            yield _sse("complete", receipt_payload)
            return

        for word in (receipt.narrative or "").split(" "):
            yield _sse("token", {"text": word + " "})
            await asyncio.sleep(0.02)
        yield _sse("complete", receipt_payload)

    return StreamingResponse(event_stream(), media_type="text/event-stream")
