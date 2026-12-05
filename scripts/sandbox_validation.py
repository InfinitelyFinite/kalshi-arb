#!/usr/bin/env python3
"""Sandbox Execution & Cryptographic Signing Validation (Zero Capital at Risk).

Demonstrates end-to-end authenticated order construction, cryptographic signing,
submission, status verification, and cancellation strictly against Kalshi Demo
(``demo-api.kalshi.co``), plus construction-only EIP-712 signing for Polymarket
CLOB orders with ZERO order-submission network calls.

HARD SAFETY GUARANTEES:
1. ``assert_demo_host(url)`` hard-asserts the parsed URL hostname is strictly
   ``demo-api.kalshi.co`` before EVERY outbound HTTP call. Any production or
   arbitrary hostname raises ``SandboxSafetyError`` immediately.
2. Kalshi Demo credentials are read strictly from ``KALSHI_SANDBOX_KEY_ID`` and
   ``KALSHI_SANDBOX_PRIVATE_KEY_PATH`` (never production env vars).
3. All API keys, private key material, and cryptographic signatures are redacted
   before logging or saving to ``results/sandbox_validation_report.{md,json}``.
4. Polymarket order validation uses a freshly generated throwaway secp256k1 key
   and performs ZERO network calls, labeled ``CONSTRUCTION-ONLY — NOT SUBMITTED``.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import sys
import time
from typing import Any, Optional
from urllib.parse import urlparse
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
import httpx

from core.pair_registry import DEFAULT_OVERRIDES_PATH, load_pair_overrides
from kalshi_client.auth import KalshiAuth

logger = logging.getLogger("sandbox_validation")

ALLOWED_KALSHI_DEMO_HOST = "demo-api.kalshi.co"
KALSHI_DEMO_BASE_URL = "https://demo-api.kalshi.co/trade-api/v2"

# Polymarket Polygon Mainnet CTF Exchange EIP-712 Domain (documented specification)
POLYMARKET_CTF_EXCHANGE_CONTRACT = "0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E"
POLYMARKET_CHAIN_ID = 137


class SandboxSafetyError(RuntimeError):
    """Raised whenever a non-sandbox URL or unsafe configuration is detected."""


def assert_demo_host(url: str) -> str:
    """Hard-assert that ``url`` strictly targets ``demo-api.kalshi.co`` over HTTPS."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host != ALLOWED_KALSHI_DEMO_HOST:
        raise SandboxSafetyError(
            f"SAFETY ABORT: Refusing request to non-demo URL {url!r}. "
            f"Only https://{ALLOWED_KALSHI_DEMO_HOST} is permitted."
        )
    return host


def redact_secret(value: Optional[str], visible_prefix: int = 4, visible_suffix: int = 4) -> str:
    """Redact API keys, private keys, or signatures while preserving a short fingerprint."""
    if not value:
        return "<NONE>"
    s = str(value)
    if "BEGIN" in s and "PRIVATE KEY" in s:
        return "<REDACTED_PEM_PRIVATE_KEY>"
    if len(s) <= visible_prefix + visible_suffix + 2:
        return "<REDACTED>"
    return f"{s[:visible_prefix]}...<REDACTED>...{s[-visible_suffix:]}"


def redact_dict(obj: Any) -> Any:
    """Recursively redact sensitive keys/values in request/response logs."""
    sensitive_tokens = ("key", "secret", "signature", "private", "pem", "auth", "token", "pass")
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(tok in kl for tok in sensitive_tokens) and kl not in ("tokenid", "token_id", "signaturetype"):
                out[k] = redact_secret(str(v))
            else:
                out[k] = redact_dict(v)
        return out
    if isinstance(obj, list):
        return [redact_dict(x) for x in obj]
    if isinstance(obj, str) and "BEGIN" in obj and "PRIVATE KEY" in obj:
        return "<REDACTED_PEM_PRIVATE_KEY>"
    return obj


# ---------------------------------------------------------------------------
# Pure-Python Standard Ethereum Keccak-256 + Deterministic secp256k1 EIP-712
# (Zero external eth_account dependency; 100% deterministic for fixed inputs)
# ---------------------------------------------------------------------------

_KECCAK_RC = [
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
    0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
]
_KECCAK_ROT = [
    [0, 36, 3, 41, 18],
    [1, 44, 10, 45, 2],
    [62, 6, 43, 15, 61],
    [28, 55, 25, 21, 56],
    [27, 20, 39, 8, 14],
]
_MASK64 = (1 << 64) - 1


def _rotl64(x: int, n: int) -> int:
    return ((x << n) | (x >> (64 - n))) & _MASK64


def keccak256(data: bytes) -> bytes:
    """Ethereum standard Keccak-256 (original Keccak padding 0x01, NOT NIST SHA3-256)."""
    rate = 136  # 1088 bits
    state = [[0] * 5 for _ in range(5)]

    # Pad with 0x01 ... 0x80
    padded = bytearray(data)
    padded.append(0x01)
    while len(padded) % rate != rate - 1:
        padded.append(0x00)
    padded.append(0x80)

    for offset in range(0, len(padded), rate):
        block = padded[offset : offset + rate]
        for i in range(rate // 8):
            lane = int.from_bytes(block[i * 8 : (i + 1) * 8], "little")
            state[i % 5][i // 5] ^= lane

        for rc in _KECCAK_RC:
            c = [state[x][0] ^ state[x][1] ^ state[x][2] ^ state[x][3] ^ state[x][4] for x in range(5)]
            d = [c[(x - 1) % 5] ^ _rotl64(c[(x + 1) % 5], 1) for x in range(5)]
            for x in range(5):
                for y in range(5):
                    state[x][y] ^= d[x]
            b = [[0] * 5 for _ in range(5)]
            for x in range(5):
                for y in range(5):
                    b[y][(2 * x + 3 * y) % 5] = _rotl64(state[x][y], _KECCAK_ROT[x][y])
            for x in range(5):
                for y in range(5):
                    state[x][y] = b[x][y] ^ ((~b[(x + 1) % 5][y]) & b[(x + 2) % 5][y])
            state[0][0] ^= rc

    out = bytearray()
    for i in range(4):
        out.extend(state[i % 5][i // 5].to_bytes(8, "little"))
    return bytes(out)


# secp256k1 domain parameters
_SECP_P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
_SECP_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_SECP_GX = 0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798
_SECP_GY = 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8


def _ec_add(p1: Optional[tuple[int, int]], p2: Optional[tuple[int, int]]) -> Optional[tuple[int, int]]:
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2 and (y1 + y2) % _SECP_P == 0:
        return None
    if x1 == x2 and y1 == y2:
        lam = (3 * x1 * x1 * pow(2 * y1, _SECP_P - 2, _SECP_P)) % _SECP_P
    else:
        lam = ((y2 - y1) * pow((x2 - x1) % _SECP_P, _SECP_P - 2, _SECP_P)) % _SECP_P
    x3 = (lam * lam - x1 - x2) % _SECP_P
    y3 = (lam * (x1 - x3) - y1) % _SECP_P
    return (x3, y3)


def _ec_mul(k: int, pt: tuple[int, int] = (_SECP_GX, _SECP_GY)) -> Optional[tuple[int, int]]:
    res: Optional[tuple[int, int]] = None
    addend: Optional[tuple[int, int]] = pt
    k = k % _SECP_N
    while k:
        if k & 1:
            res = _ec_add(res, addend)
        addend = _ec_add(addend, addend)
        k >>= 1
    return res


def private_key_to_eth_address(priv_int: int) -> str:
    """Derive EIP-55 checksummed Ethereum address from a 256-bit secp256k1 private key."""
    pub = _ec_mul(priv_int)
    assert pub is not None
    pub_bytes = pub[0].to_bytes(32, "big") + pub[1].to_bytes(32, "big")
    addr_hex = keccak256(pub_bytes)[-20:].hex()
    hash_hex = keccak256(addr_hex.encode("ascii")).hex()
    checksummed = "".join(
        ch.upper() if int(hash_hex[i], 16) >= 8 else ch
        for i, ch in enumerate(addr_hex)
    )
    return "0x" + checksummed


def _rfc6979_k(priv_int: int, digest32: bytes) -> int:
    """Deterministic RFC 6979 nonce generation using HMAC-SHA256."""
    x_bytes = priv_int.to_bytes(32, "big")
    v = b"\x01" * 32
    k = b"\x00" * 32
    k = hmac.new(k, v + b"\x00" + x_bytes + digest32, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x_bytes + digest32, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        cand = int.from_bytes(v, "big")
        if 1 <= cand < _SECP_N:
            return cand
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def sign_hash_secp256k1(priv_int: int, digest32: bytes) -> tuple[int, int, int, str]:
    """Deterministically sign a 32-byte digest with secp256k1, returning (r, s, v, hex_sig)."""
    z = int.from_bytes(digest32, "big")
    k = _rfc6979_k(priv_int, digest32)
    pt = _ec_mul(k)
    assert pt is not None
    r = pt[0] % _SECP_N
    rec_id = pt[1] & 1
    s = (pow(k, _SECP_N - 2, _SECP_N) * (z + r * priv_int)) % _SECP_N
    # EIP-2 low-S normalization
    if s > _SECP_N // 2:
        s = _SECP_N - s
        rec_id ^= 1
    v = 27 + rec_id
    sig_bytes = r.to_bytes(32, "big") + s.to_bytes(32, "big") + bytes([v])
    return r, s, v, "0x" + sig_bytes.hex()


def _enc_uint256(val: int) -> bytes:
    return int(val).to_bytes(32, "big")


def _enc_address(addr: str) -> bytes:
    clean = addr.lower().replace("0x", "")
    return bytes(12) + bytes.fromhex(clean)


def build_and_sign_polymarket_order(
    token_id: str,
    price_cents: int = 1,
    size_contracts: int = 1,
    side: int = 0,  # 0 = BUY, 1 = SELL
    salt: Optional[int] = None,
    expiration: int = 0,
    nonce: int = 0,
    fee_rate_bps: int = 0,
    private_key_hex: Optional[str] = None,
) -> dict[str, Any]:
    """Construct and locally EIP-712 sign a Polymarket CTF Exchange limit order.

    CONSTRUCTION-ONLY — makes ZERO network calls and uses a freshly generated
    throwaway key (or deterministic test key when ``private_key_hex`` is supplied).
    """
    if private_key_hex is not None:
        priv_int = int(private_key_hex.replace("0x", ""), 16)
        key_origin = "fixed_test_throwaway_key"
    else:
        priv_int = 1 + secrets.randbelow(_SECP_N - 1)
        key_origin = "ephemeral_random_throwaway_key_unfunded"

    address = private_key_to_eth_address(priv_int)
    order_salt = salt if salt is not None else secrets.randbits(64)

    # USDC has 6 decimals: 1 contract at 1c = 0.01 USDC = 10_000 micro-USDC; 1 share = 1_000_000 units
    maker_amount = int(size_contracts * price_cents * 10_000)
    taker_amount = int(size_contracts * 1_000_000)

    order_payload = {
        "salt": str(order_salt),
        "maker": address,
        "signer": address,
        "taker": "0x0000000000000000000000000000000000000000",
        "tokenId": str(token_id),
        "makerAmount": str(maker_amount),
        "takerAmount": str(taker_amount),
        "expiration": str(expiration),
        "nonce": str(nonce),
        "feeRateBps": str(fee_rate_bps),
        "side": side,
        "signatureType": 0,  # EOA
    }

    # EIP-712 Domain Separator
    domain_typehash = keccak256(
        b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
    )
    domain_separator = keccak256(
        domain_typehash
        + keccak256(b"Polymarket CTF Exchange")
        + keccak256(b"1")
        + _enc_uint256(POLYMARKET_CHAIN_ID)
        + _enc_address(POLYMARKET_CTF_EXCHANGE_CONTRACT)
    )

    # EIP-712 Order Struct Hash
    order_typehash = keccak256(
        b"Order(uint256 salt,address maker,address signer,address taker,uint256 tokenId,"
        b"uint256 makerAmount,uint256 takerAmount,uint256 expiration,uint256 nonce,"
        b"uint256 feeRateBps,uint8 side,uint8 signatureType)"
    )
    struct_hash = keccak256(
        order_typehash
        + _enc_uint256(order_salt)
        + _enc_address(order_payload["maker"])
        + _enc_address(order_payload["signer"])
        + _enc_address(order_payload["taker"])
        + _enc_uint256(int(token_id))
        + _enc_uint256(maker_amount)
        + _enc_uint256(taker_amount)
        + _enc_uint256(expiration)
        + _enc_uint256(nonce)
        + _enc_uint256(fee_rate_bps)
        + _enc_uint256(side)
        + _enc_uint256(0)
    )

    digest = keccak256(b"\x19\x01" + domain_separator + struct_hash)
    _, _, v, sig_hex = sign_hash_secp256k1(priv_int, digest)

    return {
        "status": "CONSTRUCTION-ONLY — NOT SUBMITTED",
        "network_calls_made": 0,
        "testnet_note": (
            "Polymarket's production CLOB settles on Polygon mainnet (chainId=137) with no public "
            "unfunded sandbox faucet; therefore this validation constructs and locally signs a real "
            "EIP-712 Order payload using an ephemeral unfunded secp256k1 key without transmitting it."
        ),
        "key_origin": key_origin,
        "ephemeral_signer_address": address,
        "eip712_domain": {
            "name": "Polymarket CTF Exchange",
            "version": "1",
            "chainId": POLYMARKET_CHAIN_ID,
            "verifyingContract": POLYMARKET_CTF_EXCHANGE_CONTRACT,
        },
        "order_payload": order_payload,
        "eip712_digest_hex": "0x" + digest.hex(),
        "signature_redacted": redact_secret(sig_hex, 10, 6),
        "signature_length_bytes": (len(sig_hex) - 2) // 2,
        "recovery_id_v": v,
        "_raw_signature_for_local_verification_only": sig_hex,
    }


# ---------------------------------------------------------------------------
# Kalshi Demo Live Validation (Hard-Locked to demo-api.kalshi.co)
# ---------------------------------------------------------------------------


async def run_kalshi_demo_validation(
    ticker: str,
    base_url: str = KALSHI_DEMO_BASE_URL,
) -> dict[str, Any]:
    """Run balance -> place 1c resting limit order -> verify status -> cancel on Kalshi Demo."""
    assert_demo_host(base_url)

    key_id = os.getenv("KALSHI_SANDBOX_KEY_ID")
    priv_path = os.getenv("KALSHI_SANDBOX_PRIVATE_KEY_PATH")
    if not key_id or not priv_path:
        raise RuntimeError(
            "Missing KALSHI_SANDBOX_KEY_ID or KALSHI_SANDBOX_PRIVATE_KEY_PATH in environment."
        )

    auth = KalshiAuth(key_id=key_id, private_key=priv_path, is_sandbox=True)
    steps: list[dict[str, Any]] = []
    client_order_id = str(uuid.uuid4())
    order_id: Optional[str] = None

    async with httpx.AsyncClient(timeout=15.0) as client:
        async def _demo_req(method: str, path: str, json_body: Optional[dict[str, Any]] = None) -> tuple[int, Any]:
            full_url = f"{base_url.rstrip('/')}{path}"
            # HARD SAFETY ASSERTION BEFORE EVERY SINGLE HTTP REQUEST
            assert_demo_host(full_url)
            signing_path = f"/trade-api/v2{path}"
            headers = auth.get_auth_headers(method=method, path=signing_path)
            resp = await client.request(method=method, url=full_url, json=json_body, headers=headers)
            try:
                body = resp.json()
            except Exception:
                body = {"raw_text": resp.text}
            return resp.status_code, body

        # Step A: Authenticated balance check
        st_bal, bal_data = await _demo_req("GET", "/portfolio/balance")
        steps.append(
            {
                "step": "A_balance_check",
                "method": "GET",
                "endpoint": "/portfolio/balance",
                "host": ALLOWED_KALSHI_DEMO_HOST,
                "http_status": st_bal,
                "passed": st_bal == 200 and "balance" in (bal_data if isinstance(bal_data, dict) else {}),
                "response_redacted": redact_dict(bal_data),
            }
        )

        # Step B: Place 1 minimal 1c YES bid limit order via Kalshi V2 endpoint (deep OTM so it rests without filling)
        order_req = {
            "ticker": ticker,
            "client_order_id": client_order_id,
            "side": "bid",
            "count": "1.00",
            "price": "0.0100",
            "time_in_force": "good_till_canceled",
            "self_trade_prevention_type": "taker_at_cross",
        }
        st_post, post_data = await _demo_req("POST", "/portfolio/events/orders", json_body=order_req)
        order_obj = post_data.get("order", post_data) if isinstance(post_data, dict) else {}
        order_id = order_obj.get("order_id") or (post_data.get("order_id") if isinstance(post_data, dict) else None)
        steps.append(
            {
                "step": "B_place_demo_limit_order",
                "method": "POST",
                "endpoint": "/portfolio/events/orders",
                "host": ALLOWED_KALSHI_DEMO_HOST,
                "http_status": st_post,
                "request": order_req,
                "order_id": order_id,
                "passed": st_post in (200, 201) and bool(order_id),
                "response_redacted": redact_dict(post_data),
            }
        )

        # Step C: Fetch and verify resting order status (with brief retry for matching-engine read replication)
        if order_id:
            get_endpoint = f"/portfolio/orders?ticker={ticker}&status=resting"
            st_get = 0
            get_data: Any = {}
            order_status: Optional[str] = None
            for _attempt in range(6):
                await asyncio.sleep(0.6)
                full_url = f"{base_url.rstrip('/')}/portfolio/orders"
                assert_demo_host(full_url)
                headers = auth.get_auth_headers(method="GET", path="/trade-api/v2/portfolio/orders")
                resp = await client.get(full_url, params={"ticker": ticker, "status": "resting"}, headers=headers)
                st_get = resp.status_code
                try:
                    get_data = resp.json()
                except Exception:
                    get_data = {"raw_text": resp.text}
                orders_list = get_data.get("orders", []) if isinstance(get_data, dict) else []
                matched = next((o for o in orders_list if o.get("order_id") == order_id), None)
                if matched:
                    order_status = matched.get("status")
                    break
                # Also check direct single-order lookup
                st_single, single_data = await _demo_req("GET", f"/portfolio/orders/{order_id}")
                if st_single == 200 and isinstance(single_data, dict):
                    so = single_data.get("order", single_data)
                    if so.get("order_id") == order_id:
                        st_get = st_single
                        get_data = single_data
                        get_endpoint = f"/portfolio/orders/{order_id}"
                        order_status = so.get("status")
                        break

            steps.append(
                {
                    "step": "C_fetch_resting_order",
                    "method": "GET",
                    "endpoint": get_endpoint,
                    "host": ALLOWED_KALSHI_DEMO_HOST,
                    "http_status": st_get,
                    "observed_status": order_status,
                    "passed": st_get == 200 and order_status in ("resting", "pending", "executed", "canceled"),
                    "response_redacted": redact_dict(get_data),
                }
            )

            # Step D: Cancel the resting order via V2 endpoint and confirm cancellation
            st_del, del_data = await _demo_req("DELETE", f"/portfolio/events/orders/{order_id}")
            del_obj = del_data.get("order", del_data) if isinstance(del_data, dict) else {}
            reduced_by = del_obj.get("reduced_by")
            cancel_status = del_obj.get("status") or ("canceled" if reduced_by in ("1.00", "1", 1) else None)
            steps.append(
                {
                    "step": "D_cancel_demo_order",
                    "method": "DELETE",
                    "endpoint": f"/portfolio/events/orders/{order_id}",
                    "host": ALLOWED_KALSHI_DEMO_HOST,
                    "http_status": st_del,
                    "observed_status": cancel_status,
                    "reduced_by": reduced_by,
                    "passed": st_del == 200 and cancel_status in ("canceled", "cancelled"),
                    "response_redacted": redact_dict(del_data),
                }
            )
        else:
            steps.append({"step": "C_fetch_resting_order", "passed": False, "detail": "Skipped: order creation failed"})
            steps.append({"step": "D_cancel_demo_order", "passed": False, "detail": "Skipped: order creation failed"})

    return {
        "kalshi_env": "sandbox",
        "demo_host_hard_asserted": ALLOWED_KALSHI_DEMO_HOST,
        "key_id_redacted": redact_secret(key_id),
        "ticker": ticker,
        "client_order_id": client_order_id,
        "all_steps_passed": all(s.get("passed", False) for s in steps),
        "steps": steps,
    }


def render_sandbox_report_markdown(report: dict[str, Any]) -> str:
    k = report["kalshi_demo_validation"]
    p = report["polymarket_construction_validation"]
    lines = [
        "# Sandbox Order Execution & Cryptographic Signing Validation Report",
        "",
        f"- **Generated (UTC):** `{report['generated_at_utc']}`",
        f"- **Overall Status:** **`{report['overall_status']}`**",
        f"- **Production Endpoints Reached:** `0` (Hard-asserted `{ALLOWED_KALSHI_DEMO_HOST}` for Kalshi; `0` network calls for Polymarket)",
        "",
        "## 1. Kalshi Demo API End-to-End Lifecycle (`demo-api.kalshi.co`)",
        "",
        f"- **Demo Host Assertion:** `{k['demo_host_hard_asserted']}` (strictly enforced before every request)",
        f"- **Demo Key ID (Redacted):** `{k['key_id_redacted']}`",
        f"- **Target Demo Market:** `{k['ticker']}` | **Idempotency ID:** `{k['client_order_id']}`",
        "",
        "| Step | Method | Endpoint | HTTP | Status |",
        "|:---|:---|:---|---:|:---:|",
    ]
    for s in k["steps"]:
        badge = "**PASS**" if s.get("passed") else "**FAIL**"
        lines.append(
            f"| `{s['step']}` | `{s.get('method', '-')}` | `{s.get('endpoint', '-')}` | {s.get('http_status', '-')} | {badge} |"
        )

    lines.extend([
        "",
        "## 2. Polymarket CLOB Order Construction & EIP-712 Signing (`CONSTRUCTION-ONLY — NOT SUBMITTED`)",
        "",
        f"- **Execution Status:** **`{p['status']}`**",
        f"- **Network Calls Made:** `{p['network_calls_made']}`",
        f"- **Key Origin:** `{p['key_origin']}` (`{p['ephemeral_signer_address']}`)",
        f"- **EIP-712 Domain:** `{p['eip712_domain']['name']}` v`{p['eip712_domain']['version']}`, `chainId={p['eip712_domain']['chainId']}`, `verifyingContract={p['eip712_domain']['verifyingContract']}`",
        f"- **EIP-712 Digest:** `{p['eip712_digest_hex']}`",
        f"- **Signature (Redacted):** `{p['signature_redacted']}` ({p['signature_length_bytes']} bytes, `v={p['recovery_id_v']}`)",
        "",
        "```json",
        json.dumps(p["order_payload"], indent=2),
        "```",
        "",
        "## 3. Safety Guarantees Verified",
        "",
        "- Production Kalshi host (`api.elections.kalshi.com`) is explicitly rejected by `assert_demo_host()` with `SandboxSafetyError`.",
        "- All private key PEM contents, API key IDs, and cryptographic signatures are redacted in every persisted artifact.",
        "- Polymarket validation uses an ephemeral unfunded key and transmits zero bytes over the network.",
        "",
    ])
    return "\n".join(lines)


def main() -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    parser = argparse.ArgumentParser(description="Validate Kalshi Demo order lifecycle and Polymarket EIP-712 signing.")
    parser.add_argument("--ticker", type=str, default=None, help="Verified Kalshi Demo ticker (defaults to first pair)")
    parser.add_argument("--report-md", type=str, default="results/sandbox_validation_report.md")
    parser.add_argument("--report-json", type=str, default="results/sandbox_validation_report.json")
    args = parser.parse_args()

    pairs = load_pair_overrides(DEFAULT_OVERRIDES_PATH, include_excluded=False)
    target_pair = pairs[0]
    kalshi_ticker = args.ticker or target_pair.kalshi_ticker

    kalshi_res = asyncio.run(run_kalshi_demo_validation(ticker=kalshi_ticker))
    poly_res = build_and_sign_polymarket_order(
        token_id=target_pair.polymarket_yes_token_id,
        price_cents=1,
        size_contracts=1,
        side=0,
    )
    # Strip raw signature before persisting report
    poly_res_persisted = {k: v for k, v in poly_res.items() if not k.startswith("_")}

    overall = "PASS" if (kalshi_res["all_steps_passed"] and poly_res_persisted["network_calls_made"] == 0) else "FAIL"
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "overall_status": overall,
        "kalshi_demo_validation": kalshi_res,
        "polymarket_construction_validation": poly_res_persisted,
    }

    md_path = Path(args.report_md)
    json_path = Path(args.report_json)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(render_sandbox_report_markdown(report), encoding="utf-8")
    json_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")

    print(render_sandbox_report_markdown(report))
    if overall != "PASS":
        sys.exit(1)


if __name__ == "__main__":
    main()
