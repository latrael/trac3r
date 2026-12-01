"""Opt-in live smoke. Each case spends its protocol's fee on the configured API."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from demo.agent_demo import HEADERS, api_origin, payment_reference, submit  # noqa: E402
from demo.demo_data import clean_dataset  # noqa: E402

pytestmark = pytest.mark.skipif(
    os.environ.get("TRAC3R_RUN_LIVE_E2E") != "1",
    reason="Set TRAC3R_RUN_LIVE_E2E=1 to authorize a real payment",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["x402", "mpp"])
async def test_paid_verification(protocol):
    origin = api_origin(os.environ["TRAC3R_API_URL"])
    recipient = os.environ[f"TRAC3R_{protocol.upper()}_RECIPIENT"]
    key = os.environ[f"TRAC3R_{protocol.upper()}_BUYER_KEY"]
    network = os.getenv("TRAC3R_X402_NETWORK", "eip155:8453")
    body = {"dataset": clean_dataset}

    quote = await submit(protocol, origin, body)
    assert quote.status_code == 402, quote.text
    assert HEADERS[protocol][0] in quote.headers

    paid = await submit(protocol, origin, body, key=key, recipient=recipient, network=network)
    assert paid.status_code == 200, paid.text
    assert payment_reference(protocol, paid)
    result = paid.json()
    assert result["status"] == "verified"
    assert result["trustScore"] >= 0.85

    async with httpx.AsyncClient(timeout=30) as http:
        lookup = await http.get(f"{origin}/verify/{result['hash']}")
    assert lookup.status_code == 200, lookup.text
    assert lookup.json()["result"] == "match"
    assert lookup.json()["hash"] == result["hash"]
