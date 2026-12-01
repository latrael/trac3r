from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError
from starlette.concurrency import run_in_threadpool

from aws.dynamodb import get_verification_record, put_verification_record
from engine.analyzer import analyze
from models.request import VerifyRequest
from models.response import VerifyResponse
from utils.hash import generate_hash

logger = logging.getLogger(__name__)


class VerificationUnavailable(Exception):
    """The verification record could not be written to DynamoDB."""

    def __init__(self, verification_hash: str):
        super().__init__("Verification storage is unavailable")
        self.verification_hash = verification_hash


def _normalize_stored_timestamp(value: Any) -> Any:
    if not isinstance(value, str) or not value:
        return value
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    parsed = parsed.astimezone(timezone.utc).replace(microsecond=0)
    return parsed.isoformat().replace("+00:00", "Z")


async def verify_and_store(payload: VerifyRequest) -> VerifyResponse:
    return await run_in_threadpool(_verify_and_store, payload)


def _verify_and_store(payload: VerifyRequest) -> VerifyResponse:
    dataset = [row.model_dump(mode="json") for row in payload.dataset]
    analysis = analyze(dataset)
    trust_score = analysis["trustScore"]
    flags = analysis["flags"]
    status = "verified" if analysis["status"] == "verified" else "flagged"
    timestamp = datetime.now(timezone.utc)
    verification_hash = generate_hash(
        dataset=dataset,
        trustScore=trust_score,
        flags=flags,
        algorithm=payload.algorithm,
        timestamp=timestamp,
        status=status,
    )

    result = VerifyResponse(
        status=status,
        trustScore=trust_score,
        flags=flags,
        hash=verification_hash,
        algorithm=payload.algorithm,
        timestamp=timestamp,
    )
    try:
        put_verification_record({**result.model_dump(mode="json"), "dataset": dataset})
    except (BotoCoreError, ClientError) as exc:
        logger.error("Verification write failed for %s (%s)", verification_hash, type(exc).__name__)
        raise VerificationUnavailable(verification_hash) from exc

    return result


async def get_verification_result(hash_value: str) -> dict[str, Any]:
    record = await run_in_threadpool(get_verification_record, hash_value)
    if not record:
        return {"result": "not_found", "hash": hash_value}

    status = str(record.get("status", "")).lower()
    result = "flagged" if status == "flagged" else "match"
    return {
        "result": result,
        "originalTimestamp": _normalize_stored_timestamp(record.get("timestamp")),
        "hash": record.get("hash", hash_value),
    }
