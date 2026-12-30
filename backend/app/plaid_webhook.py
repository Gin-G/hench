"""Check that a webhook really comes from Plaid.

Plaid signs each one: the ``Plaid-Verification`` header is an ES256 JWT holding
the SHA-256 of the body, under a key fetched from Plaid by its id. This is what
stands in for the Cloudflare Access login on that one path, since Plaid cannot
sign in (https://plaid.com/docs/api/webhooks/webhook-verification/).
"""
from __future__ import annotations

import hashlib
import hmac
import time

import jwt
import plaid
from plaid.model.webhook_verification_key_get_request import WebhookVerificationKeyGetRequest

from .plaid_client import get_plaid_client

# Older than this is a replay, by Plaid's own advice.
_MAX_AGE = 5 * 60
# Ask Plaid about unknown keys this often at most, so made-up ids sent by
# anyone cannot turn into a stream of calls to it.
_ASK_EVERY = 2.0

_keys: dict[str, jwt.PyJWK] = {}
_asked = float("-inf")


def _key(kid: str) -> jwt.PyJWK:
    global _asked
    if kid in _keys:
        return _keys[kid]
    if time.monotonic() - _asked < _ASK_EVERY:
        raise jwt.InvalidTokenError("too many unknown keys")
    _asked = time.monotonic()
    try:
        found = get_plaid_client().webhook_verification_key_get(
            WebhookVerificationKeyGetRequest(key_id=kid)
        ).to_dict()["key"]
    except plaid.ApiException as exc:
        raise jwt.InvalidTokenError(f"Plaid does not know key: {exc.status}") from exc
    if found.get("expired_at") is not None:
        raise jwt.InvalidTokenError("key has expired")
    _keys[kid] = jwt.PyJWK({k: found[k] for k in ("alg", "crv", "kid", "kty", "use", "x", "y")})
    return _keys[kid]


def verify(token: str | None, body: bytes) -> None:
    """Raise jwt.PyJWTError unless Plaid signed exactly this body just now.
    Blocking: it may call Plaid for a key."""
    if not token:
        raise jwt.InvalidTokenError("no signature")
    header = jwt.get_unverified_header(token)
    if header.get("alg") != "ES256" or not isinstance(header.get("kid"), str):
        raise jwt.InvalidTokenError("not signed the way Plaid does")
    claims = jwt.decode(
        token, _key(header["kid"]).key, algorithms=["ES256"], options={"require": ["iat"]}
    )
    if time.time() - claims["iat"] > _MAX_AGE:
        raise jwt.InvalidTokenError("too old")
    if not hmac.compare_digest(
        str(claims.get("request_body_sha256", "")), hashlib.sha256(body).hexdigest()
    ):
        raise jwt.InvalidTokenError("signed for another body")
