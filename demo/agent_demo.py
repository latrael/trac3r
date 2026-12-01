"""Preview or pay for one TRAC3R verification from a buyer's machine."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from eth_account import Account
from mpp import Receipt
from mpp.client import Mpp
from mpp.errors import PaymentError as MppPaymentError
from mpp.methods.tempo import OUSD, TempoAccount
from mpp.methods.tempo import client as tempo
from x402 import x402Client
from x402.http import decode_payment_response_header, x402HTTPClient
from x402.mechanisms.evm.exact import ExactEvmClientScheme
from x402.mechanisms.evm.signers import EthAccountSigner
from x402.schemas.errors import PaymentError as X402PaymentError

from demo.demo_data import clean_dataset, tampered_dataset

BASE_USDC = {
    "eip155:8453": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
    "eip155:84532": "0x036cbd53842c5426634e7929541ec2318f3dcf7e",
}
ROUTES = {"x402": "/verify", "mpp": "/mpp/verify"}
HEADERS = {
    "x402": ("Payment-Required", "Payment-Response"),
    "mpp": ("WWW-Authenticate", "Payment-Receipt"),
}
MAX_ATOMIC_AMOUNT = 10_000


def api_origin(value: str) -> str:
    url = urlsplit(value)
    localhost = url.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        not url.hostname
        or url.username is not None
        or url.path not in {"", "/"}
        or url.query
        or url.fragment
        or (url.scheme != "https" and not (localhost and url.scheme == "http"))
    ):
        raise ValueError("Use an HTTPS API origin or a local HTTP origin")
    return f"{url.scheme}://{url.netloc}"


async def submit(protocol, origin, body, *, key=None, recipient=None, network="eip155:8453"):
    url = origin + ROUTES[protocol]
    if key and protocol == "mpp":
        method = tempo.charge(
            account=TempoAccount.from_key(key),
            currency=OUSD,
            expected_recipients=[recipient],
            allowed_chain_ids=[4217],
            max_atomic_amount=MAX_ATOMIC_AMOUNT,
        )
        async with Mpp(methods=[method], allowed_origins=[origin], max_payment_retries=1) as buyer:
            return await buyer.fetch(url, method="POST", json=body)

    async with httpx.AsyncClient(timeout=60) as http:
        quote = await http.post(url, json=body)
        if not key or quote.status_code != 402:
            return quote

        signer = EthAccountSigner(Account.from_key(key))
        client = x402Client().register(network, ExactEvmClientScheme(signer=signer))

        def allowed_terms(version, offers):
            return [
                offer for offer in offers
                if version == 2
                and offer.scheme == "exact"
                and offer.network == network
                and offer.asset.lower() == BASE_USDC[network]
                and offer.pay_to.lower() == recipient.lower()
                and 0 < int(offer.amount) <= MAX_ATOMIC_AMOUNT
            ]

        client.register_policy(allowed_terms)
        headers, _ = await x402HTTPClient(client).handle_402_response(
            quote.headers, quote.content, url
        )
        return await http.post(url, headers=headers, json=body)


def payment_reference(protocol, response):
    receipt = response.headers.get(HEADERS[protocol][1])
    if not receipt:
        return None
    if protocol == "mpp":
        payment = Receipt.from_payment_receipt(receipt)
        return payment.reference if payment.status == "success" else None

    settlement = decode_payment_response_header(receipt)
    return settlement.transaction if settlement.success else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("protocol", choices=ROUTES)
    parser.add_argument("--api", default=os.environ.get("TRAC3R_API_URL", "http://localhost:8000"))
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--dataset", choices=("clean", "tampered"), default="clean")
    inputs.add_argument("--input", type=Path, help="Path to a JSON verification request")
    parser.add_argument("--network", choices=BASE_USDC, default="eip155:8453")
    parser.add_argument("--pay", action="store_true", help="Authorize one charge up to 0.01 plus fees")
    parser.add_argument("--recipient", help="Expected receiving wallet for a paid request")
    args = parser.parse_args()
    key = None
    if args.pay:
        key = os.environ.get("TRAC3R_BUYER_KEY")
        if not key or not args.recipient:
            parser.error("--pay requires TRAC3R_BUYER_KEY and --recipient")

    if args.input:
        try:
            body = json.loads(args.input.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            parser.error(f"Cannot read request JSON ({type(exc).__name__})")
        if not isinstance(body, dict) or not isinstance(body.get("dataset"), list):
            parser.error("Request JSON must be an object with a dataset array")
    else:
        body = {"dataset": clean_dataset if args.dataset == "clean" else tampered_dataset}
    try:
        response = asyncio.run(submit(
            args.protocol, api_origin(args.api), body,
            key=key, recipient=args.recipient, network=args.network,
        ))
    except (ValueError, httpx.HTTPError, httpx.InvalidURL, MppPaymentError, X402PaymentError) as exc:
        parser.exit(
            1, f"{type(exc).__name__} during request. Check the wallet before retrying a paid call.\n"
        )

    challenge, receipt = HEADERS[args.protocol]
    print(f"HTTP {response.status_code}")
    for header in (challenge, receipt):
        if header in response.headers:
            print(f"{header}: {response.headers[header]}")
    try:
        print(json.dumps(response.json(), indent=2))
    except ValueError:
        print(response.text)
    if args.pay:
        return 0 if response.is_success and payment_reference(args.protocol, response) else 1
    return 0 if response.status_code == 402 and challenge in response.headers else 1


if __name__ == "__main__":
    raise SystemExit(main())
