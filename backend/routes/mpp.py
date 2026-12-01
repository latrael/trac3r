from __future__ import annotations

from fastapi import APIRouter, Request, Response
from mpp.server import PaymentRequired

from models.request import VerifyRequest
from models.response import VerifyResponse
from routes.fulfillment import fulfill_verification
from services.mpp_gate import MPP_ROUTE, settle_mpp

router = APIRouter(tags=["verify"])


@router.post(
    MPP_ROUTE,
    response_model=VerifyResponse,
    responses={
        402: {"description": "Tempo OUSD payment required"},
        503: {"description": "Payment or verification service unavailable"},
    },
)
async def post_mpp_verify(body: VerifyRequest, request: Request) -> Response:
    payment = await settle_mpp(request)
    if isinstance(payment, PaymentRequired):
        challenge = payment.challenge
        return Response(
            challenge.body, status_code=challenge.status, headers=dict(challenge.headers)
        )

    receipt = payment.receipt
    return await fulfill_verification(
        body, receipt.reference, {"Payment-Receipt": receipt.to_payment_receipt()}
    )
