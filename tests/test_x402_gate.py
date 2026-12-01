"""Exercise x402 v2 over real SDK headers and an offline CDP transport."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import Mock

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from eth_account import Account
from fastapi.testclient import TestClient
from x402 import x402ClientSync
from x402.http.utils import (
    decode_payment_required_header,
    decode_payment_response_header,
    encode_payment_signature_header,
)
from x402.mechanisms.evm.exact import ExactEvmClientScheme
from x402.mechanisms.evm.signers import EthAccountSigner

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from main import app  # noqa: E402
from routes import fulfillment  # noqa: E402
from services import verification  # noqa: E402

BASE = "eip155:8453"
BASE_SEPOLIA = "eip155:84532"
BASE_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
SEPOLIA_USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
RECIPIENT = "0x1111111111111111111111111111111111111111"
TRANSACTION = "0x" + "ab" * 32
PAYLOAD = {
    "algorithm": "trac3r-v1",
    "dataset": [{"timestamp": "2026-04-29T19:00:00Z", "source": "node1", "value": 1200}],
}


@pytest.fixture
def facilitator(monkeypatch):
    monkeypatch.setenv("X402_ENABLED", "true")
    monkeypatch.setenv("X402_PAY_TO", RECIPIENT)
    monkeypatch.delenv("X402_NETWORK", raising=False)
    monkeypatch.delenv("X402_PRICE", raising=False)
    monkeypatch.setenv("CDP_API_KEY_ID", "test-cdp-key")
    signing_key = ec.derive_private_key(1, ec.SECP256R1())
    monkeypatch.setenv(
        "CDP_API_KEY_SECRET",
        signing_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode(),
    )

    settle = Mock(return_value=httpx.Response(
        200, json={"success": True, "transaction": TRANSACTION, "network": BASE}
    ))
    http_client = httpx.AsyncClient
    transport = httpx.MockTransport(settle)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **options: http_client(transport=transport, **options))
    return settle, signing_key.public_key()


@pytest.fixture
def stored_records(monkeypatch):
    records = {}
    monkeypatch.setattr(
        verification, "put_verification_record", lambda record: records.update({record["hash"]: record})
    )
    monkeypatch.setattr(verification, "get_verification_record", records.get)
    return records


@pytest.fixture
def client(facilitator, stored_records):
    with TestClient(app) as http:
        yield http, stored_records


def _signed_payment(client):
    unpaid = client.post("/verify", json=PAYLOAD)
    assert unpaid.status_code == 402, unpaid.text
    offer = decode_payment_required_header(unpaid.headers["Payment-Required"])
    buyer = x402ClientSync()
    buyer.register(BASE, ExactEvmClientScheme(EthAccountSigner(Account.create())))
    return buyer.create_payment_payload(offer)


def _submit_payment(client, payment, body=PAYLOAD):
    return client.post(
        "/verify",
        json=body,
        headers={"Payment-Signature": encode_payment_signature_header(payment)},
    )


def test_quote_defaults_to_base_mainnet(client, facilitator):
    http, records = client
    settle, _ = facilitator
    response = http.post("/verify", json=PAYLOAD, headers={"Origin": "https://example.test"})
    assert response.status_code == 402
    assert response.headers["Cache-Control"] == "no-store"
    assert "payment-required" in response.headers["Access-Control-Expose-Headers"].lower()

    offer = decode_payment_required_header(response.headers["Payment-Required"])
    assert offer.x402_version == 2
    assert offer.resource.url.endswith("/verify")
    [accept] = offer.accepts
    assert (accept.scheme, accept.network, accept.asset) == ("exact", BASE, BASE_USDC)
    assert (accept.pay_to, accept.amount) == (RECIPIENT, "10000")
    assert accept.extra == {
        "name": "USD Coin",
        "version": "2",
        "assetTransferMethod": "eip3009",
        "paymentFlow": "upfront",
    }
    settle.assert_not_called()
    assert records == {}


def test_sepolia_requires_explicit_network(facilitator, monkeypatch):
    settle, _ = facilitator
    monkeypatch.setenv("X402_NETWORK", BASE_SEPOLIA)
    monkeypatch.setenv("X402_PRICE", "$0.025000")
    monkeypatch.delenv("CDP_API_KEY_SECRET")
    with TestClient(app) as http:
        response = http.post("/verify", json=PAYLOAD)
    assert response.status_code == 402
    [accept] = decode_payment_required_header(response.headers["Payment-Required"]).accepts
    assert (accept.network, accept.asset, accept.amount) == (BASE_SEPOLIA, SEPOLIA_USDC, "25000")
    settle.assert_not_called()


def test_signed_retry_settles_once_and_returns_existing_proof_shape(client, facilitator):
    http, records = client
    settle, cdp_public_key = facilitator
    payment = _signed_payment(http)
    response = _submit_payment(http, payment)

    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    receipt = decode_payment_response_header(response.headers["Payment-Response"])
    assert receipt.success and receipt.transaction == TRANSACTION and receipt.network == BASE
    settle.assert_called_once()
    request = settle.call_args.args[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.cdp.coinbase.com/platform/v2/x402/settle"
    scheme, token = request.headers["Authorization"].split(" ", 1)
    assert scheme == "Bearer"
    claims = jwt.decode(token, cdp_public_key, algorithms=["ES256"])
    assert claims["sub"] == "test-cdp-key"
    assert claims["uris"] == ["POST api.cdp.coinbase.com/platform/v2/x402/settle"]
    upstream = json.loads(request.content)
    assert upstream["x402Version"] == 2
    assert upstream["paymentRequirements"]["payTo"] == RECIPIENT
    assert upstream["paymentPayload"]["payload"]["authorization"]["value"] == "10000"

    proof_hash = response.json()["hash"]
    assert len(records) == 1
    proof = http.get(f"/verify/{proof_hash}")
    assert proof.status_code == 200
    assert proof.json()["hash"] == proof_hash
    assert "Payment-Response" not in proof.headers


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("scheme", "upto"),
        ("network", BASE_SEPOLIA),
        ("asset", SEPOLIA_USDC),
        ("amount", "1"),
        ("pay_to", "0x2222222222222222222222222222222222222222"),
        (
            "extra",
            {
                "name": "USD Coin",
                "version": "2",
                "paymentFlow": "upfront",
                "assetTransferMethod": "permit2",
            },
        ),
    ],
)
def test_changed_offer_is_rejected_without_contacting_facilitator(client, facilitator, field, value):
    http, records = client
    settle, _ = facilitator
    payment = _signed_payment(http)
    setattr(payment.accepted, field, value)
    response = _submit_payment(http, payment)
    assert response.status_code == 402
    assert "Payment-Required" in response.headers
    settle.assert_not_called()
    assert records == {}


def test_invalid_body_and_malformed_signature_do_not_settle(client, facilitator):
    http, records = client
    settle, _ = facilitator
    payment = _signed_payment(http)
    invalid_body = _submit_payment(http, payment, body={"dataset": []})
    malformed_signature = http.post("/verify", json=PAYLOAD, headers={"Payment-Signature": "invalid"})
    assert invalid_body.status_code == 422
    assert malformed_signature.status_code == 400
    settle.assert_not_called()
    assert records == {}


@pytest.mark.parametrize(("reason", "status"), [("insufficient_funds", 402), ("settlement_pending", 503)])
def test_facilitator_failure_keeps_receipt_without_creating_a_proof(client, facilitator, reason, status):
    http, records = client
    settle, _ = facilitator
    settle.return_value = httpx.Response(200, json={
        "success": False, "errorReason": reason, "network": BASE,
        "transaction": TRANSACTION if status == 503 else "",
    })
    payment = _signed_payment(http)
    response = _submit_payment(http, payment)
    assert response.status_code == status
    assert "Payment-Required" not in response.headers
    receipt = decode_payment_response_header(response.headers["Payment-Response"])
    assert not receipt.success and receipt.error_reason == reason
    assert records == {}


def test_settlement_timeout_does_not_requote_or_store(client, facilitator):
    http, records = client
    settle, _ = facilitator
    settle.side_effect = httpx.ReadTimeout("test timeout")
    payment = _signed_payment(http)
    response = _submit_payment(http, payment)
    assert response.status_code == 503
    assert "Reconcile" in response.json()["detail"]
    assert "Payment-Required" not in response.headers
    assert records == {}


def test_storage_failure_returns_settlement_receipt_and_proof_hash(client, monkeypatch):
    http, _ = client

    async def failed_write(body):
        raise verification.VerificationUnavailable("0xexample")

    monkeypatch.setattr(fulfillment, "verify_and_store", failed_write)
    payment = _signed_payment(http)
    response = _submit_payment(http, payment)
    assert response.status_code == 503
    assert response.json()["detail"]["hash"] == "0xexample"
    assert decode_payment_response_header(response.headers["Payment-Response"]).success


@pytest.mark.parametrize(
    ("setting", "value"),
    [("CDP_API_KEY_SECRET", ""), ("X402_ENABLED", "false"), ("X402_PRICE", "$0.0000001")],
)
def test_unavailable_x402_fails_closed_only_for_paid_route(stored_records, facilitator, monkeypatch, setting, value):
    settle, _ = facilitator
    monkeypatch.setenv(setting, value)
    with TestClient(app) as http:
        assert http.post("/verify", json=PAYLOAD).status_code == 503
        assert http.get("/health").json() == {"status": "ok"}
        assert http.get("/verify/unknown").json() == {"result": "not_found", "hash": "unknown"}
    settle.assert_not_called()
    assert stored_records == {}
