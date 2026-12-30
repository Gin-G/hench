"""A test case with a migrated, empty database and the API to call."""
import logging
import os
import subprocess
import sys
import unittest
from datetime import date
from decimal import Decimal as D
from pathlib import Path

from sqlalchemy import text

from app import tenancy, users
from app.db import SessionLocal, engine
from app.models import Account, Item, Transaction

from . import DATABASE

_migrated = False
logging.disable(logging.INFO)


@unittest.skipUnless(DATABASE, "needs HENCH_TEST_DATABASE_URL")
class DatabaseCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        global _migrated
        if not _migrated:
            async with engine.begin() as c:
                await c.execute(text("DROP SCHEMA public CASCADE"))
                await c.execute(text("CREATE SCHEMA public"))
            subprocess.run(
                [sys.executable, "-m", "alembic", "upgrade", "head"],
                cwd=Path(__file__).parent.parent, check=True, env=os.environ, capture_output=True,
            )
            _migrated = True
        async with engine.begin() as c:
            await c.execute(text("TRUNCATE users RESTART IDENTITY CASCADE"))
        self.session = SessionLocal()
        # Who the API takes for signed in, with no Access in front.
        self.user = await users.owner(self.session)
        await users.unlock(self.session, self.user)
        tenancy.set_user(self.user.id)

    async def asyncTearDown(self):
        await self.session.close()
        await engine.dispose()  # the next test has its own event loop

    async def bank(self, item_id="bank", *accounts, name="Test Bank"):
        """An Item and its accounts: (id, type, subtype, balance)."""
        self.session.add(Item(item_id=item_id, institution_name=name, access_token=f"token-{item_id}"))
        await self.session.flush()
        for account_id, kind, subtype, balance in accounts or [("chk", "depository", "checking", "1000")]:
            self.session.add(
                Account(account_id=account_id, item_id=item_id, name=account_id, type=kind,
                        subtype=subtype, current_balance=D(balance))
            )
        await self.session.commit()

    async def spend(self, id, amount, name="Shop", on=date(2026, 12, 10), account="chk", item="bank", **kw):
        pfc = kw.pop("pfc", ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_SUPERSTORES"))
        kw.setdefault("category_primary", pfc[0])
        kw.setdefault("category_detailed", pfc[1])
        self.session.add(
            Transaction(transaction_id=id, account_id=account, item_id=item, amount=D(amount), date=on,
                        name=name, pfc_primary=pfc[0], pfc_detailed=pfc[1], **kw)
        )
        await self.session.commit()

    async def call(self, method, path, json=None, status=200):
        """A request to the API, as the signed-in user."""
        import httpx

        from app.main import app

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            r = await c.request(method, path, json=json)
        self.assertEqual(r.status_code, status, r.text)
        return r.json() if r.content else None

    async def categories(self):
        """Category by transaction, as the transactions list shows it."""
        rows = (await self.call("GET", "/transactions"))["transactions"]
        return {r["transaction_id"]: (r["category_primary"], r["category_detailed"]) for r in rows}
