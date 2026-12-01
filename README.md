# TRAC3R

TRAC3R detects potential anomalies in timestamped sensor readings. It checks each source for duplicate or conflicting readings, irregular sampling gaps, sharp deviations from a local trend, and sustained level shifts. A paid verification returns structured evidence, detector coverage, a score, and a proof hash stored in DynamoDB.

| Route | Payment | Challenge → credential → receipt |
| --- | --- | --- |
| `POST /verify` | x402 v2 exact. Base mainnet USDC. Defaults to $0.01. | `Payment-Required` → `Payment-Signature` → `Payment-Response` |
| `POST /mpp/verify` | MPP Tempo charge. Tempo mainnet OUSD. Defaults to 0.01 OUSD. | `WWW-Authenticate` → `Authorization: Payment …` → `Payment-Receipt` |
| `GET /verify/{hash}` | Free proof lookup | |
| `GET /health` | Free liveness check | |

Both paid routes accept `{"dataset":[{"timestamp":"2026-04-29T19:00:00Z","source":"node1","value":1200}]}`. Submit one to 500 rows with a source name and finite numeric value within DynamoDB's range. Source names and the optional `algorithm` label can contain up to 128 characters each. Timestamps without an offset are interpreted as UTC. A valid unpaid request returns HTTP 402. A paid retry returns the report after settlement and storage.

Use a separate source name for each sensor and metric. Aim for at least 12 recent readings per source. Read `findings` for the anomaly types and original one-based row numbers, and check `coverage.pointScoredRows` before relying on a `verified` result. See the [methods, thresholds, and response contract](docs/ANOMALY_DETECTION.md).

## Run locally

Use Python 3.11 or newer. The service starts without payment credentials. Paid routes return HTTP 503 when their configuration is unavailable.

```sh
python3 -m venv backend/venv
backend/venv/bin/python -m pip install -r backend/requirements-dev.txt
backend/venv/bin/uvicorn main:app --app-dir backend --port 8000
```

Set credentials through the deployment's secret manager or a local `.env`. Configure AWS credentials through the usual boto3 credential chain. The DynamoDB table defaults to `trac3r-verifications` and uses `hash` as its string partition key. To provision the table with your configured AWS identity, run:

```sh
PYTHONPATH=backend backend/venv/bin/python -c 'from dotenv import load_dotenv; load_dotenv(); from aws.dynamodb import ensure_table; ensure_table()'
```

### x402 on Base

```dotenv
X402_PAY_TO=0x<your-base-recipient>
CDP_API_KEY_ID=<your-cdp-key-id>
CDP_API_KEY_SECRET=<your-cdp-key-secret>
# Optional settings
X402_NETWORK=eip155:8453
X402_PRICE=$0.01
```

The mainnet payment offer uses Base USDC `0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913` and settles through the authenticated CDP facilitator. For Base Sepolia development, set `X402_NETWORK=eip155:84532` and a development recipient. That network uses the public x402 facilitator. `X402_ENABLED=false` disables the route. [CDP facilitator documentation](https://docs.cdp.coinbase.com/x402/seller/facilitator)

When migrating an existing Sepolia deployment, replace its `X402_NETWORK` override with `eip155:8453` and configure the mainnet recipient and CDP credentials together.

### MPP on Tempo

```dotenv
MPP_PAY_TO=0x<your-tempo-recipient>
MPP_SECRET_KEY=<persistent-random-secret>
MPP_REALM=api.example.com
MPP_PRICE=0.01
# Choose one replay store.
MPP_SQLITE_PATH=.trac3r-mpp.sqlite3
# MPP_REDIS_URL=rediss://<shared-redis-host>
```

Generate a secret with `openssl rand -hex 32`. Share it and the realm across replicas. Mount SQLite on durable local storage for a single host. Use a shared persistent Redis instance with eviction disabled for multiple hosts. Keep replay records across deployments. Set `MPP_RPC_URL` to override the SDK's Tempo mainnet RPC. `MPP_ENABLED=false` disables the route.

The MPP offer uses Tempo mainnet chain `4217`, OUSD `0x20c0000000000000000000006a37da5c996874be`, and six decimals. The default price is 10,000 atomic units. Clients pay their own network fees and must retry with the same body bytes. [Tempo MPP Python SDK](https://mpp.dev/sdk/python)

## Preview and pay

```sh
# Get a 402 offer without a buyer key or payment.
backend/venv/bin/python -m demo.agent_demo x402
backend/venv/bin/python -m demo.agent_demo mpp --dataset tampered
backend/venv/bin/python -m demo.agent_demo x402 --input request.json

# Run offline tests. Live payment tests are skipped by default.
backend/venv/bin/python -m pytest -q
```

For a browser preview, run `python3 -m http.server 5500 --directory frontend` and open `http://localhost:5500`. The page decodes the two payment offers and uses the same [sample datasets](frontend/datasets.json) as the CLI. The Postman collection also includes short requests to preview the offers. To spend from a buyer's own wallet, set `TRAC3R_BUYER_KEY` in the buyer's shell and run one explicitly authorized request:

```sh
backend/venv/bin/python -m demo.agent_demo x402 --pay --recipient "$TRAC3R_X402_RECIPIENT"
backend/venv/bin/python -m demo.agent_demo mpp --pay --recipient "$TRAC3R_MPP_RECIPIENT"
```

The demo caps the payment at 0.01 USDC or OUSD per request, plus applicable network fees. Use `--input request.json` to analyze your dataset, `--api` for a different service origin, or `--network eip155:84532` for Base Sepolia. The old `POST /agent/verify` browser sponsorship route has been removed. Migrate callers to a buyer-side client.

## Settlement recovery and rollout

If a settled request returns HTTP 503 with a receipt and proof hash, save the receipt and look up the hash before contacting the operator. If the settlement outcome is unclear, check the facilitator or chain before signing another payment. Settlement and the DynamoDB write run separately. Recovery from a failed write requires operator reconciliation.

For cutover, run the offline suite and inspect each deployed 402 offer. Then approve one real payment per route using the buyer demo above or the opt-in live smoke test. The live test uses `TRAC3R_RUN_LIVE_E2E=1`, `TRAC3R_API_URL`, and per-rail `TRAC3R_X402_BUYER_KEY`, `TRAC3R_MPP_BUYER_KEY`, `TRAC3R_X402_RECIPIENT`, and `TRAC3R_MPP_RECIPIENT`. Reconcile the receipts and proof lookup hashes before switching traffic. See the [payment revamp plan](docs/PAYMENT_REVAMP.md).
