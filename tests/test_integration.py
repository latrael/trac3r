"""Integration tests for the FastAPI /verify routes wired to DynamoDB.

DynamoDB and settlement are stubbed so the suite runs offline. Protocol
behavior is covered in the payment gate tests.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402
from moto import mock_aws  # noqa: E402
from x402.http.utils import decode_payment_response_header  # noqa: E402
from x402.schemas import SettleResponse  # noqa: E402

from aws.dynamodb import ensure_table  # noqa: E402
from main import app  # noqa: E402
from services.x402_gate import get_x402_gate  # noqa: E402
from utils.hash import generate_hash  # noqa: E402


CLEAN_PAYLOAD = {
    "dataset": [
        {"timestamp": "2026-04-29T19:00:00Z", "source": "node1", "value": 1200},
        {"timestamp": "2026-04-29T19:01:00Z", "source": "node2", "value": 1210},
        {"timestamp": "2026-04-29T19:02:00Z", "source": "node1", "value": 1190},
    ],
    "algorithm": "trac3r-v1",
}

TAMPERED_PAYLOAD = {
    "dataset": [
        {"timestamp": "2026-04-29T19:00:00Z", "source": "node1", "value": 1200},
        {"timestamp": "2026-04-29T19:00:00Z", "source": "node2", "value": 1210},
        {"timestamp": "2026-04-29T19:01:00Z", "source": "node1", "value": 1190},
        {"timestamp": "2026-04-29T19:02:00Z", "source": "node2", "value": 7200},
    ],
    "algorithm": "trac3r-v1",
}


class SettledPayment:
    async def settle(self, request):
        return SettleResponse(success=True, transaction="0x" + "ab" * 32, network="eip155:8453")


class IntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        aws = mock_aws()
        aws.start()
        self.addCleanup(aws.stop)
        ensure_table()
        app.dependency_overrides[get_x402_gate] = SettledPayment
        self.addCleanup(app.dependency_overrides.pop, get_x402_gate)
        self.client = TestClient(app)

    def test_health(self):
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"status": "ok"})

    def test_verify_clean_returns_verified(self):
        resp = self.client.post("/verify", json=CLEAN_PAYLOAD)
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(decode_payment_response_header(resp.headers["Payment-Response"]).success)
        body = resp.json()
        self.assertEqual(body["status"], "verified")
        self.assertGreaterEqual(body["trustScore"], 0.85)
        self.assertEqual(body["flags"], [])
        self.assertTrue(body["hash"].startswith("0x"))
        self.assertEqual(body["algorithm"], "trac3r-v1")
        self.assertIn("timestamp", body)

    def test_verify_tampered_returns_flagged(self):
        resp = self.client.post("/verify", json=TAMPERED_PAYLOAD)
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["status"], "flagged")
        self.assertLessEqual(body["trustScore"], 0.70)
        self.assertGreaterEqual(len(body["flags"]), 1)

    def test_verify_accepts_mixed_naive_and_offset_timestamps(self):
        dataset = [dict(row) for row in CLEAN_PAYLOAD["dataset"]]
        dataset[1]["timestamp"] = "2026-04-29T19:01:00"
        resp = self.client.post("/verify", json={**CLEAN_PAYLOAD, "dataset": dataset})
        self.assertEqual(resp.status_code, 200, resp.text)

    def test_unstorable_dataset_is_rejected_before_payment(self):
        for path in ("/verify", "/mpp/verify"):
            for value in (float("nan"), 1e-131, 1e126):
                with self.subTest(path=path, value=value):
                    dataset = [{**CLEAN_PAYLOAD["dataset"][0], "value": value}]
                    body = json.dumps({**CLEAN_PAYLOAD, "dataset": dataset})
                    response = self.client.post(
                        path, content=body, headers={"Content-Type": "application/json"}
                    )
                    self.assertEqual(response.status_code, 422, response.text)
                    self.assertNotIn("payment-response", response.headers)
                    self.assertNotIn("payment-receipt", response.headers)

    def test_status_is_normalized_to_verified_or_flagged_only(self):
        warning_payload = {
            "dataset": [
                {"timestamp": "2026-04-29T19:00:00Z", "source": "node1", "value": 1200},
                {"timestamp": "2026-04-29T19:01:00Z", "source": "node2", "value": 1210},
            ],
            "algorithm": "trac3r-v1",
        }
        resp = self.client.post("/verify", json=warning_payload)
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertIn(resp.json()["status"], ("verified", "flagged"))

    def test_get_verify_not_found(self):
        resp = self.client.get("/verify/0xdoesnotexist")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(), {"result": "not_found", "hash": "0xdoesnotexist"}
        )

    def test_get_verify_match_after_post(self):
        post = self.client.post("/verify", json=CLEAN_PAYLOAD)
        h = post.json()["hash"]
        resp = self.client.get(f"/verify/{h}")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["result"], "match")
        self.assertEqual(body["hash"], h)
        self.assertTrue(body["originalTimestamp"].endswith("Z"))

    def test_get_verify_flagged_after_post(self):
        post = self.client.post("/verify", json=TAMPERED_PAYLOAD)
        h = post.json()["hash"]
        resp = self.client.get(f"/verify/{h}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["result"], "flagged")

    def test_hash_deterministic(self):
        dataset = CLEAN_PAYLOAD["dataset"]
        ts = "2026-04-29T19:03:00Z"
        a = generate_hash(
            dataset=dataset,
            trustScore=0.94,
            flags=[],
            algorithm="trac3r-v1",
            timestamp=ts,
            status="verified",
        )
        b = generate_hash(
            dataset=dataset,
            trustScore=0.94,
            flags=[],
            algorithm="trac3r-v1",
            timestamp=ts,
            status="verified",
        )
        self.assertEqual(a, b)
        self.assertTrue(a.startswith("0x") and len(a) == 66)

        c = generate_hash(
            dataset=dataset,
            trustScore=0.93,
            flags=[],
            algorithm="trac3r-v1",
            timestamp=ts,
            status="verified",
        )
        self.assertNotEqual(a, c)


if __name__ == "__main__":
    unittest.main()
