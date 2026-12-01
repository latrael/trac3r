from __future__ import annotations

import logging

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from mpp.server import PaymentRequired

from models.request import VerifyRequest
from models.response import VerifyResponse
from services.mpp_gate import MPP_ROUTE, settle_mpp
from services.verification import VerificationUnavailable, verify_and_store

logger = logging.getLogger(__name__)
router = APIRouter(tags=["verify"])


@router.post(
    MPP_ROUTE,
    response_model=VerifyResponse,
    responses={402: {"description": "Tempo OUSD payment required"}},
)
async def post_mpp_verify(body: VerifyRequest, request: Request) -> Response:
    payment = await settle_mpp(request)
    if isinstance(payment, PaymentRequired):
        challenge = payment.challenge
        return Response(
            challenge.body, status_code=challenge.status, headers=dict(challenge.headers)
        )

    try:
        result = await verify_and_store(body)
    except VerificationUnavailable as exc:
        logger.error(
            "MPP payment %s settled but proof %s could not be stored",
            payment.receipt.reference,
            exc.verification_hash,
        )
        return payment.with_receipt(
            JSONResponse(
                {"detail": {
                    "message": "Payment settled but verification storage is unavailable",
                    "hash": exc.verification_hash,
                }},
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )
        )

    return payment.with_receipt(
        JSONResponse(result.model_dump(mode="json"), headers={"Cache-Control": "no-store"})
    )
