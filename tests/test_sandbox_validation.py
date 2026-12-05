"""Offline security & determinism tests for `scripts/sandbox_validation.py`."""

from __future__ import annotations

import httpx
import pytest

from scripts.sandbox_validation import (
    SandboxSafetyError,
    assert_demo_host,
    build_and_sign_polymarket_order,
    redact_dict,
    redact_secret,
)


def test_hard_demo_host_assertion_blocks_prod_and_arbitrary_hosts() -> None:
    assert assert_demo_host("https://demo-api.kalshi.co/trade-api/v2/portfolio/balance") == "demo-api.kalshi.co"

    for unsafe in [
        "https://api.elections.kalshi.com/trade-api/v2/portfolio/orders",
        "https://external-api.kalshi.com/trade-api/v2/portfolio/events/orders",
        "http://demo-api.kalshi.co/trade-api/v2/portfolio/balance",  # non-HTTPS rejected
        "https://evil-demo-api.kalshi.co.attacker.com/trade-api/v2",
        "https://clob.polymarket.com/order",
    ]:
        with pytest.raises(SandboxSafetyError):
            assert_demo_host(unsafe)


def test_secret_and_pem_redaction() -> None:
    assert redact_secret("-----BEGIN RSA PRIVATE KEY-----\nMIIE...\n-----END RSA PRIVATE KEY-----") == "<REDACTED_PEM_PRIVATE_KEY>"
    red = redact_dict({
        "api_key": "96d61234-abcd-5678-ef01-23456789684f",
        "KALSHI-ACCESS-SIGNATURE": "base64sigvalue1234567890abcdef",
        "order_id": "ord-123",
        "pem": "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----",
    })
    assert "<REDACTED>" in red["api_key"]
    assert "abcd-5678" not in red["api_key"]
    assert "<REDACTED>" in red["KALSHI-ACCESS-SIGNATURE"]
    assert red["pem"] == "<REDACTED_PEM_PRIVATE_KEY>"
    assert red["order_id"] == "ord-123"


def test_polymarket_eip712_deterministic_and_zero_network_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    # Block all httpx network traffic to prove ZERO network calls are attempted
    def _forbid_network(*args, **kwargs):
        raise AssertionError("Polymarket construction-only validation attempted a network call!")

    monkeypatch.setattr(httpx.Client, "request", _forbid_network)
    monkeypatch.setattr(httpx.AsyncClient, "request", _forbid_network)

    fixed_key = "0x" + "11" * 32
    r1 = build_and_sign_polymarket_order(
        token_id="54533043819946592547517511176940999955633860128497669742211153063842200957669",
        price_cents=1,
        size_contracts=1,
        side=0,
        salt=123456789,
        private_key_hex=fixed_key,
    )
    r2 = build_and_sign_polymarket_order(
        token_id="54533043819946592547517511176940999955633860128497669742211153063842200957669",
        price_cents=1,
        size_contracts=1,
        side=0,
        salt=123456789,
        private_key_hex=fixed_key,
    )

    assert r1["status"] == "CONSTRUCTION-ONLY — NOT SUBMITTED"
    assert r1["network_calls_made"] == 0
    assert r1["signature_length_bytes"] == 65
    assert r1["recovery_id_v"] in (27, 28)
    assert r1["eip712_digest_hex"] == r2["eip712_digest_hex"]
    assert r1["_raw_signature_for_local_verification_only"] == r2["_raw_signature_for_local_verification_only"]
    assert r1["ephemeral_signer_address"] == r2["ephemeral_signer_address"]

