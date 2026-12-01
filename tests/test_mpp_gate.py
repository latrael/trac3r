"""Offline Tempo MPP tests with SDK challenges and simulated onchain receipts."""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from eth_abi import encode as abi_encode
from eth_account import Account
from eth_utils import keccak
from fastapi.testclient import TestClient
from moto import mock_aws
from mpp import Challenge, Credential, Receipt
from mpp.methods.tempo import OUSD, PATH_USD, intents
from mpp.methods.tempo._attribution import encode
from pytempo import Call, TempoTransaction
from redis.exceptions import ConnectionError as RedisConnectionError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from aws.dynamodb import ensure_table, get_table  # noqa: E402
from main import app  # noqa: E402
from routes import mpp as mpp_route  # noqa: E402
from services import mpp_gate  # noqa: E402
from services.verification import VerificationUnavailable  # noqa: E402

ROUTE = "/mpp/verify"
RECIPIENT = "0x" + "11" * 20
PAYER = "0x" + "22" * 20
TRANSACTION = "0x" + "33" * 32
PAYLOAD = {
    "dataset": [
        {"timestamp": "2026-04-29T19:00:00Z", "source": "node1", "value": 1200},
        {"timestamp": "2026-04-29T19:01:00Z", "source": "node1", "value": 1210},
        {"timestamp": "2026-04-29T19:02:00Z", "source": "node1", "value": 1190},
    ],
    "algorithm": "trac3r-v1",
}


@pytest.fixture(autouse=True)
def payment_config(monkeypatch, tmp_path):
    monkeypatch.setenv("MPP_ENABLED", "true")
    monkeypatch.setenv("MPP_PAY_TO", RECIPIENT)
    monkeypatch.setenv("MPP_REALM", "trac3r.test")
    monkeypatch.setenv("MPP_SECRET_KEY", "sdk-test-secret-with-no-live-use")
    monkeypatch.setenv("MPP_PRICE", "0.01")
    monkeypatch.setenv("MPP_SQLITE_PATH", str(tmp_path / "replay.sqlite"))
    monkeypatch.setenv("MPP_RPC_URL", "https://tempo-rpc.example.invalid")
    monkeypatch.delenv("MPP_REDIS_URL", raising=False)


@pytest.fixture
def tempo_rpc(monkeypatch):
    calls = []
    config = {"receipt": None, "chain_id": 4217}

    async def rpc_call(url, method, params, *, client):
        assert url == "https://tempo-rpc.example.invalid"
        calls.append(method)
        if method == "eth_chainId":
            return hex(config["chain_id"])
        assert params == [TRANSACTION]
        if method == "eth_getTransactionReceipt":
            return config["receipt"]
        if method == "eth_getTransactionByHash":
            return None  # Optional funding currency lookup.
        pytest.fail(f"Unexpected Tempo RPC method {method}")

    monkeypatch.setattr(intents, "_rpc_call", rpc_call)
    return config, calls


def challenge(client):
    response = client.post(ROUTE, json=PAYLOAD)
    assert response.status_code == 402, response.text
    assert response.headers["cache-control"] == "no-store"
    assert "payment-required" not in response.headers
    return Challenge.from_www_authenticate(response.headers["www-authenticate"])


def transfer_receipt(offer, payer, transaction):
    return {
        "status": "0x1",
        "transactionHash": transaction,
        "from": payer,
        "logs": [{
            "address": OUSD,
            "topics": [
                "0x" + keccak(text="TransferWithMemo(address,address,uint256,bytes32)").hex(),
                "0x" + payer[2:].lower().zfill(64),
                "0x" + RECIPIENT[2:].zfill(64),
                encode(offer.id, offer.realm),
            ],
            "data": "0x" + f"{int(offer.request['amount']):064x}",
        }],
    }


def payment_credential(client, config):
    offer = challenge(client)
    config["receipt"] = transfer_receipt(offer, PAYER, TRANSACTION)
    credential = Credential(
        challenge=offer.to_echo(),
        payload={"type": "hash", "hash": TRANSACTION},
        source=f"did:pkh:eip155:4217:{PAYER}",
    )
    return {"Authorization": credential.to_authorization()}


def test_mpp_challenge_and_request_validation(tempo_rpc):
    _, calls = tempo_rpc
    with TestClient(app) as client:
        invalid = client.post(ROUTE, json={"dataset": [], "algorithm": "trac3r-v1"})
        assert invalid.status_code == 422
        assert "www-authenticate" not in invalid.headers

        offer = challenge(client)
        assert (offer.method, offer.intent, offer.realm) == ("tempo", "charge", "trac3r.test")
        assert offer.request["amount"] == "10000"
        assert offer.request["currency"] == OUSD
        assert offer.request["recipient"] == RECIPIENT
        assert offer.request["methodDetails"] == {"chainId": 4217}
        assert offer.digest.startswith("sha-256=")
        assert not calls


def test_mpp_rejects_altered_body_before_rpc(tempo_rpc):
    config, calls = tempo_rpc
    with TestClient(app) as client:
        headers = payment_credential(client, config)
        changed = {**PAYLOAD, "algorithm": "different"}
        rejected = client.post(ROUTE, json=changed, headers=headers)
        assert rejected.status_code in (402, 403), rejected.text
        assert "payment-receipt" not in rejected.headers
        assert not calls


def test_mpp_payment_receipt_and_replay_persists_across_restart(tempo_rpc):
    config, _ = tempo_rpc
    with mock_aws():
        ensure_table()
        with TestClient(app) as client:
            headers = payment_credential(client, config)

            def post(_):
                return client.post(ROUTE, json=PAYLOAD, headers=headers)

            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(post, range(2)))
            paid, rejected = sorted(results, key=lambda response: response.status_code)
            assert paid.status_code == 200, paid.text
            assert rejected.status_code == 403, rejected.text
            assert "payment-receipt" not in rejected.headers
            receipt = Receipt.from_payment_receipt(paid.headers["payment-receipt"])
            assert receipt.reference == TRANSACTION
            assert receipt.status == "success"
            assert paid.headers["cache-control"] == "no-store"
            proof = client.get(f"/verify/{paid.json()['hash']}")
            assert proof.json()["result"] == "match"

        with TestClient(app) as restarted:
            replayed = restarted.post(ROUTE, json=PAYLOAD, headers=headers)
            assert replayed.status_code == 403, replayed.text
            assert "payment-receipt" not in replayed.headers
            assert get_table().scan(Select="COUNT")["Count"] == 1


def test_mpp_rpc_failure_does_not_issue_new_challenge(tempo_rpc):
    config, calls = tempo_rpc
    config["chain_id"] = 42431
    with TestClient(app) as client:
        headers = payment_credential(client, config)
        failed = client.post(ROUTE, json=PAYLOAD, headers=headers)
        assert failed.status_code == 503, failed.text
        assert "www-authenticate" not in failed.headers
        assert "payment-receipt" not in failed.headers
        assert calls == ["eth_chainId"]


@pytest.mark.parametrize("receipt_available", [True, False])
def test_mpp_signed_payment_handles_ambiguous_submission(monkeypatch, receipt_available):
    with mock_aws(), TestClient(app) as client:
        ensure_table()
        offer = challenge(client)
        buyer = Account.from_key(bytes([0x42]) * 32)
        memo = bytes.fromhex(encode(offer.id, offer.realm)[2:])
        transfer = keccak(text="transferWithMemo(address,uint256,bytes32)")[:4] + abi_encode(
            ["address", "uint256", "bytes32"], [RECIPIENT, int(offer.request["amount"]), memo]
        )
        tx = TempoTransaction.create(
            chain_id=4217,
            gas_limit=100_000,
            max_fee_per_gas=20_000_000_000,
            max_priority_fee_per_gas=1,
            nonce=0,
            nonce_key=(1 << 256) - 1,
            fee_token=PATH_USD,
            valid_before=int(datetime.fromisoformat(offer.expires).timestamp()),
            calls=(Call.create(to=OUSD, data=transfer),),
        ).sign(buyer.key.to_0x_hex())
        raw_tx = "0x" + tx.encode().hex()
        tx_hash = "0x" + keccak(tx.encode()).hex()
        calls = []

        async def rpc_call(_client, url, *, json, **kwargs):
            assert url == "https://tempo-rpc.example.invalid"
            method = json["method"]
            calls.append(method)
            if method == "eth_sendRawTransactionSync":
                assert json["params"][0] == raw_tx
                raise httpx.ReadTimeout("mock provider did not return the submitted receipt")
            assert method == "eth_getTransactionReceipt"
            assert json["params"] == [tx_hash]
            if not receipt_available:
                raise httpx.ReadTimeout("mock receipt lookup timed out")
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={
                    "jsonrpc": "2.0",
                    "id": json["id"],
                    "result": transfer_receipt(offer, buyer.address, tx_hash),
                },
            )

        monkeypatch.setattr(httpx.AsyncClient, "post", rpc_call)
        credential = Credential(
            challenge=offer.to_echo(),
            payload={"type": "transaction", "signature": raw_tx},
            source=f"did:pkh:eip155:4217:{buyer.address}",
        )
        result = client.post(
            ROUTE, json=PAYLOAD, headers={"Authorization": credential.to_authorization()}
        )
        assert calls == ["eth_sendRawTransactionSync", "eth_getTransactionReceipt"]
        assert "www-authenticate" not in result.headers
        assert result.headers["cache-control"] == "no-store"
        if receipt_available:
            assert result.status_code == 200, result.text
            receipt = Receipt.from_payment_receipt(result.headers["payment-receipt"])
            assert receipt.reference == tx_hash
        else:
            assert result.status_code == 503, result.text
            assert "payment-receipt" not in result.headers
            assert get_table().scan(Select="COUNT")["Count"] == 0


def test_mpp_receipt_survives_proof_write_failure(monkeypatch, tempo_rpc):
    config, _ = tempo_rpc
    proof_hash = "0x" + "44" * 32

    async def failed_write(body):
        raise VerificationUnavailable(proof_hash)

    monkeypatch.setattr(mpp_route, "verify_and_store", failed_write)
    with TestClient(app) as client:
        headers = payment_credential(client, config)
        failed = client.post(ROUTE, json=PAYLOAD, headers=headers)
        assert failed.status_code == 503, failed.text
        assert failed.json()["detail"]["hash"] == proof_hash
        assert "www-authenticate" not in failed.headers
        receipt = Receipt.from_payment_receipt(failed.headers["payment-receipt"])
        assert receipt.reference == TRANSACTION


def test_mpp_does_not_offer_payment_when_redis_is_down(monkeypatch):
    class UnavailableRedis:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def ping(self):
            raise RedisConnectionError("test connection unavailable")

    monkeypatch.delenv("MPP_SQLITE_PATH")
    monkeypatch.setenv("MPP_REDIS_URL", "redis://redis.example.invalid")
    monkeypatch.setattr(mpp_gate.Redis, "from_url", lambda *args, **kwargs: UnavailableRedis())
    with TestClient(app) as client:
        failed = client.post(ROUTE, json=PAYLOAD)
        assert failed.status_code == 503, failed.text
        assert "www-authenticate" not in failed.headers
        assert failed.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("misconfigured", ["secret", "store", "disabled", "bad_enabled"])
def test_mpp_unavailable_without_payment_configuration(monkeypatch, misconfigured):
    if misconfigured == "secret":
        monkeypatch.delenv("MPP_SECRET_KEY")
    elif misconfigured == "store":
        monkeypatch.setenv("MPP_SQLITE_PATH", ":memory:")
    elif misconfigured == "disabled":
        monkeypatch.setenv("MPP_ENABLED", "false")
    else:
        monkeypatch.setenv("MPP_ENABLED", "flase")
    with TestClient(app) as client:
        failed = client.post(ROUTE, json=PAYLOAD)
        assert failed.status_code == 503, failed.text
        assert "www-authenticate" not in failed.headers
        assert client.get("/health").status_code == 200
