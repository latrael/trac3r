from __future__ import annotations

import logging
from typing import Annotated

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from x402.http.constants import PAYMENT_RESPONSE_HEADER
from x402.http.utils import encode_payment_response_header

from models.request import VerifyRequest
from models.response import VerifyResponse
from routes.fulfillment import NO_STORE, fulfill_verification
from services.verification import get_verification_result
from services.x402_gate import X402Gate, get_x402_gate

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/verify", tags=["verify"])


@router.post(
    "",
    response_model=VerifyResponse,
    responses={
        402: {"description": "x402 payment required or rejected"},
        503: {"description": "Payment or verification service unavailable"},
    },
)
async def post_verify(
    body: VerifyRequest,
    request: Request,
    gate: Annotated[X402Gate | None, Depends(get_x402_gate)],
) -> Response:
    if gate is None:
        raise HTTPException(503, "x402 payments are unavailable", headers=NO_STORE)

    payment = await gate.settle(request)
    return await fulfill_verification(
        body, payment.transaction, {PAYMENT_RESPONSE_HEADER: encode_payment_response_header(payment)}
    )


@router.get("/{hash_value}")
async def get_verify(hash_value: str) -> dict:
    try:
        return await get_verification_result(hash_value)
    except (BotoCoreError, ClientError) as exc:
        logger.warning("Proof lookup failed (%s)", type(exc).__name__)
        raise HTTPException(503, "Verification storage is unavailable", headers=NO_STORE) from exc
