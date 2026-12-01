from __future__ import annotations

import logging

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from models.request import VerifyRequest
from services.verification import VerificationUnavailable, verify_and_store

logger = logging.getLogger(__name__)
NO_STORE = {"Cache-Control": "no-store"}


async def fulfill_verification(
    body: VerifyRequest, reference: str, receipt_headers: dict[str, str]
) -> JSONResponse:
    headers = {**NO_STORE, **receipt_headers}
    try:
        result = await verify_and_store(body)
    except VerificationUnavailable as exc:
        logger.error(
            "Payment %s settled but proof %s could not be stored", reference, exc.verification_hash
        )
        raise HTTPException(
            503,
            detail={
                "message": "Payment settled but verification storage is unavailable",
                "hash": exc.verification_hash,
            },
            headers=headers,
        ) from exc
    return JSONResponse(result.model_dump(mode="json"), headers=headers)
