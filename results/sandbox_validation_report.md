# Sandbox Order Execution & Cryptographic Signing Validation Report

- **Generated (UTC):** `2026-11-28T15:38:15.334279+00:00`
- **Overall Status:** **`PASS`**
- **Production Endpoints Reached:** `0` (Hard-asserted `demo-api.kalshi.co` for Kalshi; `0` network calls for Polymarket)

## 1. Kalshi Demo API End-to-End Lifecycle (`demo-api.kalshi.co`)

- **Demo Host Assertion:** `demo-api.kalshi.co` (strictly enforced before every request)
- **Demo Key ID (Redacted):** `96d6...<REDACTED>...684f`
- **Target Demo Market:** `KXPRESNOMD-28-GN` | **Idempotency ID:** `7af9105d-b50c-4865-aec9-3304c11cdf53`

| Step | Method | Endpoint | HTTP | Status |
|:---|:---|:---|---:|:---:|
| `A_balance_check` | `GET` | `/portfolio/balance` | 200 | **PASS** |
| `B_place_demo_limit_order` | `POST` | `/portfolio/events/orders` | 201 | **PASS** |
| `C_fetch_resting_order` | `GET` | `/portfolio/orders/01a222ce-9670-734b-b6f9-a3e1e548f66b` | 200 | **PASS** |
| `D_cancel_demo_order` | `DELETE` | `/portfolio/events/orders/01a222ce-9670-734b-b6f9-a3e1e548f66b` | 200 | **PASS** |

## 2. Polymarket CLOB Order Construction & EIP-712 Signing (`CONSTRUCTION-ONLY — NOT SUBMITTED`)

- **Execution Status:** **`CONSTRUCTION-ONLY — NOT SUBMITTED`**
- **Network Calls Made:** `0`
- **Key Origin:** `ephemeral_random_throwaway_key_unfunded` (`0x5Fa8eD3613D175B0c3fd49776C413D8C1D7924CE`)
- **EIP-712 Domain:** `Polymarket CTF Exchange` v`1`, `chainId=137`, `verifyingContract=0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E`
- **EIP-712 Digest:** `0x6ea3246244e19e820054f2d7362bebca79ed3b3eec6a9b5832fcb7da9fe0200c`
- **Signature (Redacted):** `0x968f33d6...<REDACTED>...97281c` (65 bytes, `v=28`)

```json
{
  "salt": "916312445840240939",
  "maker": "0x5Fa8eD3613D175B0c3fd49776C413D8C1D7924CE",
  "signer": "0x5Fa8eD3613D175B0c3fd49776C413D8C1D7924CE",
  "taker": "0x0000000000000000000000000000000000000000",
  "tokenId": "54533043819946592547517511176940999955633860128497669742211153063842200957669",
  "makerAmount": "10000",
  "takerAmount": "1000000",
  "expiration": "0",
  "nonce": "0",
  "feeRateBps": "0",
  "side": 0,
  "signatureType": 0
}
```

## 3. Safety Guarantees Verified

- Production Kalshi host (`api.elections.kalshi.com`) is explicitly rejected by `assert_demo_host()` with `SandboxSafetyError`.
- All private key PEM contents, API key IDs, and cryptographic signatures are redacted in every persisted artifact.
- Polymarket validation uses an ephemeral unfunded key and transmits zero bytes over the network.
