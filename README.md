# TRAC3R: Data Integrity Verification for Automated Systems

TRAC3R is an x402-enabled endpoint that analyzes potentially tampered datasets before automated systems act on them.

## The Problem

Modern systems and critical infrastructure increasingly make decisions based on live sensor readings. They respond to changing conditions immediately, often much faster than manual human oversight ever could.

That speed creates a new frontier for cyberattacks. If a bad actor manipulates the sensor data feeding an automated system, they can cause it to make unsafe or even disastrous changes before anyone has time to intervene. The system may be functioning exactly as designed while acting on data that can no longer be trusted.

## The Solution

TRAC3R adds a machine-readable trust checkpoint between incoming data and the system preparing to act on it. It analyzes a submitted dataset for discrepancies that may indicate tampering, then returns a trust score, a verification status, and human-readable flags explaining what it found.

Because the endpoint uses the x402 payment protocol, autonomous agents and other systems can request and pay for a verification as part of their normal workflow without a subscription, account, or manual payment step. Each result is cryptographically hashed and stored as an auditable verification record.

---

https://github.com/user-attachments/assets/72170249-8096-4e77-9c5f-51b8e28d7234

---

## How It Works

1. **Submit the data.** A client sends a timestamped sensor dataset to TRAC3R before using that data to make a decision.
2. **Complete the x402 payment.** TRAC3R requests a small USDC payment. The client signs the payment authorization, and the x402 facilitator verifies and settles it on Base Sepolia.
3. **Analyze for discrepancies.** TRAC3R runs deterministic checks for missing values, duplicate timestamps, unexpected timestamp gaps, major value spikes, and replayed rows.
4. **Issue a risk assessment.** The checks produce a trust score from `0.0` to `1.0`, a `verified` or `flagged` status, and an explanation of every discrepancy found. The same input always produces the same analysis.
5. **Create an audit record.** TRAC3R hashes the dataset and its verification result, then stores the full record in DynamoDB so it can be retrieved later.
6. **Act on the result.** The calling system can continue, stop, request human review, or take another action based on the returned score and status.

## System Interaction Flow

1. An agent or the demo frontend submits a dataset to `POST /verify`.
2. The x402 middleware returns `402 Payment Required` with a `payment-required` header containing the price (`$0.01 USDC`), network (`eip155:84532`), and payment address.
3. The agent signs an EIP-3009 USDC authorization with its private key and retries the request with the `X-PAYMENT` header.
4. The middleware sends the signed payload to the public facilitator, which verifies the signature and balance and settles the transfer on Base Sepolia.
5. After payment succeeds, TRAC3R analyzes the dataset, calculates the trust score and flags, generates a SHA-256 proof hash, and stores the verification record in DynamoDB.
6. The API returns the structured verification report. The proof can later be checked with `GET /verify/{hash}`.

## Run Locally

### Prerequisites

- Python 3.10 or newer
- An AWS account and DynamoDB credentials
- A Base Sepolia wallet funded with testnet ETH and USDC

### 1. Create the environment and install dependencies

```bash
python3.13 -m venv backend/venv
backend/venv/bin/pip install -r backend/requirements.txt -r backend/requirements-dev.txt -r demo/requirements.txt
```

### 2. Configure the environment

Create a `.env` file at the repository root:

```dotenv
AWS_ACCESS_KEY_ID=<your-access-key>
AWS_SECRET_ACCESS_KEY=<your-secret-key>
AWS_REGION=us-east-1

BUYER_KEY=0x<funded-base-sepolia-private-key>
X402_PAY_TO=0x<recipient-wallet-address>
X402_NETWORK=eip155:84532
X402_PRICE=$0.01
```

The default DynamoDB table name is `trac3r-verifications`. Create it if it does not already exist:

```bash
PYTHONPATH=backend backend/venv/bin/python -c "from aws.dynamodb import ensure_table; ensure_table()"
```

### 3. Start the API

```bash
backend/venv/bin/uvicorn main:app --app-dir backend --reload --port 8000
```

### 4. Start the demo frontend

In a separate terminal:

```bash
python3 -m http.server 5500 --directory frontend
```

Open http://localhost:5500 and select either dataset to run a real x402 payment and verification round trip.

### Quick Checks

```bash
# Confirm that the payment gate is active. This returns 402 Payment Required.
curl -i -X POST http://localhost:8000/verify \
  -H "Content-Type: application/json" \
  -d '{"algorithm":"trac3r-v1","dataset":[{"timestamp":"2026-04-29T19:00:00Z","source":"node1","value":1200}]}'

# Run a real signed payment through the agent script.
backend/venv/bin/python demo/agent_demo.py

# Run the offline test suite.
backend/venv/bin/python -m pytest tests/test_integration.py tests/test_analyzer.py tests/test_x402_gate.py -v

# Run the live Base Sepolia and DynamoDB end-to-end test.
backend/venv/bin/python tests/test_live_e2e.py
```

---

## Links

- Base Sepolia explorer: https://sepolia.basescan.org
- Base Sepolia USDC contract: `0x036CbD53842c5426634e7929541eC2318f3dCF7e`
- x402 facilitator: https://x402.org/facilitator
- x402 protocol: https://github.com/coinbase/x402
- Faucets: [ETH](https://portal.cdp.coinbase.com/products/faucet) · [USDC](https://faucet.circle.com)
