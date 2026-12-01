# TRAC3R payment endpoint revamp

`POST /verify` currently defaults to Base Sepolia and uses a public testnet facilitator. `POST /agent/verify` also gives the public app a buyer wallet and makes a second HTTP request back to the same service. Its payment metadata is hard-coded. The verification engine itself is already reusable across both payment protocols.

## API and payment decisions

| Route | Payment | Initial price |
| --- | --- | --- |
| `POST /verify` | x402 v2 `exact`, Base mainnet (`eip155:8453`), USDC | `$0.01` |
| `POST /mpp/verify` | MPP `tempo` `charge`, Tempo mainnet (`4217`), OUSD `0x20c0000000000000000000006a37da5c996874be` | `0.01 OUSD` |
| `GET /verify/{hash}` | Public proof lookup | Free |
| `GET /health` | Public service liveness | Free |

Both POST routes accept the existing dataset JSON and return the existing verification result. Clients receive their protocol's native challenge and receipt headers. Use the official Python SDKs in the existing FastAPI process. Require explicit recipient addresses and use the authenticated CDP facilitator for production x402. Tempo buyers cover their own transaction fees. Keep Base Sepolia as an explicit x402 development option.

- [Coinbase CDP facilitator](https://docs.cdp.coinbase.com/x402/seller/facilitator)
- [Tempo MPP Python SDK](https://mpp.dev/sdk/python)
- [MPP OUSD token reference](https://mpp.dev/sdk/typescript/core/Challenge.credentialHeader)

## Implementation

1. **x402**. Replace the app-wide payment wrapper with a gate scoped to `POST /verify`. Validate the input before settlement and confirm SDK settlement before writing a verification record. Preserve `PAYMENT-REQUIRED`, `PAYMENT-SIGNATURE`, and `PAYMENT-RESPONSE`. Confirm the offer uses Base USDC and the configured recipient. Surface facilitator failures without running the verification.
2. **MPP**. Add `POST /mpp/verify` using `pympp` with fixed OUSD and the Tempo mainnet chain ID. Bind each challenge to the verification request and use a durable atomic replay store. Validate input before settlement, emit `WWW-Authenticate` and `Payment-Receipt`, and test SDK challenge, credential, and receipt behavior with simulated Tempo RPC. Evaluate the SDK's transaction recovery and document operator reconciliation for failures between settlement and storage.
3. **Shared API and client migration**. Reuse the existing verification service and storage schema. Remove the server-owned buyer route and its self-proxy. Update the demo and docs to use a buyer-side client and show the current offers. Keep health and proof lookups available when a payment rail is unconfigured. Disabled or unconfigured paid routes return a service error. Expose challenge and receipt headers through CORS and prevent shared caching of paid responses.
4. **Validation and cutover**. Exercise both protocols offline, including malformed or invalid requests, rejected payment, successful receipt and proof lookup, and replay protection where applicable. Verify configuration and the SDK dependency install from a clean environment. A live cutover requires owner-provided recipients, CDP credentials, an MPP signing secret, persistent replay storage, and a funded buyer for each chain. After owner authorization, smoke-test one payment on each route and reconcile the receipts and stored proofs before switching traffic.

## Acceptance criteria

- An unpaid request with a valid dataset advertises the configured protocol, chain, asset, amount, and recipient.
- Failed payment creates no verification record. A settled payment returns the normal verification result and a protocol receipt.
- MPP credentials cannot be reused across datasets or to purchase another verification.
- The app can start locally without payment credentials. Its paid routes fail closed and its public reads still work.
- The runtime requires no buyer key. The offline suite uses no funded wallets, live payment providers, or AWS resources.
