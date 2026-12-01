"""An upfront USDC charge for POST /verify using x402 v2."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass

import httpx
from eth_utils import is_address, to_checksum_address
from fastapi import HTTPException, Request
from mpp.x402.cdp import COINBASE_FACILITATOR_URL, create_cdp_auth_headers
from x402 import x402ResourceServer
from x402.http import HTTPFacilitatorClient
from x402.http.constants import (
    DEFAULT_FACILITATOR_URL,
    PAYMENT_REQUIRED_HEADER,
    PAYMENT_RESPONSE_HEADER,
    PAYMENT_SIGNATURE_HEADER,
)
from x402.http.facilitator_client import (
    AuthProvider,
    CreateHeadersAuthProvider,
    FacilitatorConfig,
)
from x402.http.utils import (
    decode_payment_signature_header,
    encode_payment_required_header,
    encode_payment_response_header,
)
from x402.mechanisms.evm.exact import ExactEvmServerScheme
from x402.schemas import PaymentPayload, PaymentRequired, PaymentRequirements, ResourceInfo

logger = logging.getLogger(__name__)

BASE_MAINNET = "eip155:8453"
BASE_SEPOLIA = "eip155:84532"
USDC_ASSETS = {
    BASE_MAINNET: "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
    BASE_SEPOLIA: "0x036CbD53842c5426634e7929541eC2318f3dCF7e",
}
NO_STORE = {"Cache-Control": "no-store"}

_SETTLEMENT_TIMEOUT = httpx.Timeout(30.0, connect=5.0)
_REQUIREMENT_MATCHER = x402ResourceServer()


def _payment_required(
    request: Request, requirement: PaymentRequirements, detail: str
) -> HTTPException:
    offer = PaymentRequired(
        error=detail,
        resource=ResourceInfo(
            url=str(request.url.replace(query="")),
            description="TRAC3R dataset verification",
            mime_type="application/json",
        ),
        accepts=[requirement],
    )
    return HTTPException(
        status_code=402,
        detail=detail,
        headers={**NO_STORE, PAYMENT_REQUIRED_HEADER: encode_payment_required_header(offer)},
    )


@dataclass
class X402Gate:
    requirement: PaymentRequirements
    facilitator_url: str
    auth_provider: AuthProvider | None = None

    async def settle(self, request: Request) -> str:
        signatures = request.headers.getlist(PAYMENT_SIGNATURE_HEADER)
        if not signatures:
            raise _payment_required(request, self.requirement, "Payment required")
        try:
            if len(signatures) != 1:
                raise ValueError("Expected one payment signature")
            payload = decode_payment_signature_header(signatures[0])
        except ValueError as exc:
            raise HTTPException(400, "Malformed payment signature", headers=NO_STORE) from exc

        if (
            not isinstance(payload, PaymentPayload)
            or payload.x402_version != 2
            or not _REQUIREMENT_MATCHER.find_matching_requirements([self.requirement], payload)
        ):
            raise _payment_required(request, self.requirement, "Payment offer does not match")

        try:
            async with httpx.AsyncClient(timeout=_SETTLEMENT_TIMEOUT) as client:
                facilitator = HTTPFacilitatorClient(
                    FacilitatorConfig(
                        url=self.facilitator_url,
                        auth_provider=self.auth_provider,
                        http_client=client,
                    )
                )
                # This offer uses the upfront flow. The facilitator validates
                # the EIP-3009 authorization as part of settlement.
                result = await facilitator.settle(payload, self.requirement)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("x402 settlement request failed (%s)", type(exc).__name__)
            raise HTTPException(
                503,
                "Payment status is unknown. Reconcile the authorization before paying again.",
                headers=NO_STORE,
            ) from exc

        if result.network != self.requirement.network or (
            result.success
            and (
                not re.fullmatch(r"0x[0-9a-fA-F]{64}", result.transaction)
                or result.amount not in (None, self.requirement.amount)
            )
        ):
            raise HTTPException(
                503, "The facilitator returned an inconsistent settlement", headers=NO_STORE
            )
        receipt = encode_payment_response_header(result)
        if not result.success:
            pending = result.error_reason == "settlement_pending"
            raise HTTPException(
                503 if pending else 402,
                "Payment is pending. Reconcile before paying again."
                if pending
                else "Payment was rejected",
                headers={**NO_STORE, PAYMENT_RESPONSE_HEADER: receipt},
            )
        return receipt


def get_x402_gate() -> X402Gate | None:
    """Load a fixed offer from configuration without contacting a provider."""
    if os.getenv("X402_ENABLED", "true").strip().lower() not in {"1", "true", "yes"}:
        return None

    network = os.getenv("X402_NETWORK", BASE_MAINNET).strip()
    pay_to = os.getenv("X402_PAY_TO", "").strip()
    price = os.getenv("X402_PRICE", "$0.01").strip()
    if (
        network not in USDC_ASSETS
        or not is_address(pay_to)
        or int(pay_to, 16) == 0
        or not re.fullmatch(r"\$?[0-9]{1,72}(?:\.[0-9]{1,6})?", price)
    ):
        return None

    try:
        amount = ExactEvmServerScheme().parse_price(price, network)
    except ValueError:
        return None
    if amount.asset.lower() != USDC_ASSETS[network].lower() or int(amount.amount) <= 0:
        return None

    requirement = PaymentRequirements(
        scheme="exact",
        network=network,
        asset=amount.asset,
        amount=amount.amount,
        pay_to=to_checksum_address(pay_to),
        max_timeout_seconds=60,
        extra={
            **(amount.extra or {}),
            "assetTransferMethod": "eip3009",
            "paymentFlow": "upfront",
        },
    )
    if network == BASE_SEPOLIA:
        return X402Gate(requirement, DEFAULT_FACILITATOR_URL)

    key_id = os.getenv("CDP_API_KEY_ID", "").strip()
    key_secret = os.getenv("CDP_API_KEY_SECRET", "").strip()
    if not key_id or not key_secret:
        return None

    return X402Gate(
        requirement,
        COINBASE_FACILITATOR_URL,
        CreateHeadersAuthProvider(create_cdp_auth_headers(key_id, key_secret)),
    )
