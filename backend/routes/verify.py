from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from x402.http.constants import PAYMENT_RESPONSE_HEADER
from x402.http.utils import decode_payment_response_header

from models.request import VerifyRequest
from models.response import VerifyResponse
from services.verification import (
    VerificationUnavailable,
    get_verification_result,
    verify_and_store,
)
from services.x402_gate import NO_STORE, X402Gate, get_x402_gate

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
    response: Response,
    gate: Annotated[X402Gate | None, Depends(get_x402_gate)],
) -> VerifyResponse:
    if gate is None:
        raise HTTPException(503, "x402 payments are unavailable", headers=NO_STORE)

    receipt = await gate.settle(request)
    headers = {**NO_STORE, PAYMENT_RESPONSE_HEADER: receipt}
    try:
        result = await verify_and_store(body)
    except VerificationUnavailable as exc:
        logger.error(
            "x402 payment %s settled but proof %s could not be stored",
            decode_payment_response_header(receipt).transaction,
            exc.verification_hash,
        )
        raise HTTPException(
            503,
            detail={
                "message": "Payment settled but verification storage is unavailable",
                "hash": exc.verification_hash,
            },
            headers=headers,
        ) from exc
    response.headers.update(headers)
    return result


@router.get("/{hash_value}")
async def get_verify(hash_value: str) -> dict:
    try:
        return await get_verification_result(hash_value)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
