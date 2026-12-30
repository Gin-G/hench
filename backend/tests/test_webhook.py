"""Only Plaid can use the webhook, and only for the body it signed."""
import hashlib
import json
import time
import unittest
from unittest import mock

import jwt
from cryptography.hazmat.primitives.asymmetric import ec

from app import plaid_webhook
from app.access import install
from app.config import get_settings
from app.models import Item
from app.routers import sync

from .support import DatabaseCase

KEY, OTHER = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
BODY = json.dumps({"webhook_type": "ITEM", "webhook_code": "PENDING_EXPIRATION", "item_id": "bank"}).encode()


def sign(body=BODY, key=KEY, age=0, kid="k1", alg="ES256", **claims):
    claims = {"iat": int(time.time()) - age, "request_body_sha256": hashlib.sha256(body).hexdigest()} | claims
    return jwt.encode(claims, key, algorithm=alg, headers={"kid": kid})


class FakePlaid:
    expired_at = None
    calls = 0

    def webhook_verification_key_get(self, request):
        self.calls += 1
        jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(KEY.public_key()))
        key = jwk | {"alg": "ES256", "kid": request.key_id, "use": "sig", "expired_at": self.expired_at}
        return mock.Mock(to_dict=lambda: {"key": key})


class Signed:
    def setUp(self):
        super().setUp()
        self.plaid = FakePlaid()
        plaid_webhook._keys.clear()
        plaid_webhook._asked = float("-inf")
        p = mock.patch.object(plaid_webhook, "get_plaid_client", lambda: self.plaid)
        p.start()
        self.addCleanup(p.stop)


class Signature(Signed, unittest.TestCase):
    def refused(self, token, body=BODY):
        with self.assertRaises(jwt.PyJWTError):
            plaid_webhook.verify(token, body)

    def test_plaids_own_is_taken_and_its_key_kept(self):
        for _ in range(3):
            plaid_webhook.verify(sign(), BODY)
        self.assertEqual(self.plaid.calls, 1)

    def test_anything_else_is_not(self):
        self.refused(None)
        self.refused("nonsense")
        self.refused(sign(key=OTHER))
        self.refused(sign(age=301))
        self.refused(sign(), BODY + b" ")
        self.refused(sign(key="x" * 32, alg="HS256"))
        self.refused(jwt.encode({"iat": time.time()}, None, algorithm="none", headers={"kid": "k1"}))

    def test_an_expired_key_is_refused(self):
        self.plaid.expired_at = 1
        self.refused(sign())

    def test_made_up_keys_do_not_flood_plaid(self):
        for i in range(50):
            self.refused(sign(key=OTHER, kid=f"x{i}"))
        self.assertEqual(self.plaid.calls, 1)


class Endpoint(Signed, DatabaseCase):
    async def post(self, token, body=BODY):
        import httpx
        from fastapi import FastAPI

        # With Access in front, as when live.
        app = FastAPI()
        app.include_router(sync.router)
        install(app, get_settings())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            self.assertEqual((await c.get("/items")).status_code, 401)
            return await c.post("/webhook", content=body, headers={"plaid-verification": token} if token else {})

    async def status(self):
        return (await self.session.get(Item, "bank", populate_existing=True)).status

    async def test_reaches_the_owners_bank_only_when_signed(self):
        await self.bank()
        before = await self.status()
        await self.session.commit()
        for token in (None, sign(key=OTHER)):
            self.assertEqual((await self.post(token)).status_code, 401)
        self.assertEqual(await self.status(), before)
        await self.session.commit()
        plaid_webhook._asked = float("-inf")
        self.assertEqual((await self.post(sign())).status_code, 200)
        self.assertEqual(await self.status(), "login_required")

    async def test_an_unknown_bank_is_ignored(self):
        self.assertEqual(await sync.receive({"item_id": "nope"}), {"status": "unknown_item"})
