"""The cash-flow chart, where a month goes, syncing twice, and removing a bank."""
import json
import unittest
from decimal import Decimal as D
from types import SimpleNamespace as NS
from unittest.mock import patch

import plaid
from sqlalchemy import func, select

from app import tenancy, users
from app.models import Account, Item, RecurringStream, Transaction
from app.services import sync
from app.services.roadmap import build_roadmap, split_month

from .support import DatabaseCase, date

FIRST, LAST = date(2027, 1, 1), date(2027, 1, 31)


def entry(kind, amount, day=5, to=None, frm="checking", ref="r", pay_from="cash", paid=False):
    return NS(kind=kind, amount=D(amount), date=date(2027, 1, day), to_key=to, from_key=frm,
              payment=NS(pay_from=pay_from, paid=paid, ref_id=ref) if kind == "payment" else None)


class SplitMonth(unittest.TestCase):
    def split(self, *entries, months=1, everyday="0"):
        return split_month(list(entries), {"card"}, {"mortgage"}, FIRST, LAST, months, D(everyday))

    def test_every_dollar_goes_somewhere(self):
        m = self.split(
            entry("paycheck", "3000"), entry("payment", "200"), entry("payment", "500", to="card"),
            entry("payment", "1000", ref="mortgage"), entry("save", "300", to="sav"),
            entry("payment", "40", pay_from="card"), entry("payment", "77", paid=True), everyday="400",
        )
        self.assertEqual((m.income, m.bills, m.debt, m.savings, m.everyday, m.left),
                         (3000, 200, 1500, 300, 400, 600))

    def test_savings_sent_by_payroll_are_income_too(self):
        m = self.split(entry("paycheck", "2700"), entry("save", "300", to="sav", frm=None))
        self.assertEqual((m.income, m.savings, m.left), (3000, 300, 2700))

    def test_a_move_between_own_accounts_is_neither(self):
        m = self.split(entry("paycheck", "1000"), entry("payment", "250", frm="checking"),
                       entry("transfer", "250", day=6, to="sav", frm=None))
        self.assertEqual((m.income, m.bills), (1000, 0))
        m = self.split(entry("paycheck", "1000"), entry("transfer", "250", to="checking", frm=None))
        self.assertEqual(m.income, 1250)

    def test_outside_the_dates_and_without_pay(self):
        late = entry("payment", "99")
        late.date = date(2027, 2, 1)
        self.assertEqual(self.split(entry("paycheck", "1000"), late, months=2).income, 500)
        self.assertEqual(self.split(entry("paycheck", "1000"), late).bills, 0)
        self.assertIsNone(self.split(entry("payment", "5")))


class Chart(DatabaseCase):
    async def test_money_in_out_and_between(self):
        await self.bank("bank", ("chk", "depository", "checking", "1000"), ("card", "credit", "credit card", "50"))
        await self.spend("pay", "-2000", "ACME PAYROLL", pfc=("INCOME", "INCOME_WAGES"))
        await self.spend("food", "300", account="card", pfc=("FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"))
        # The card's payment: out of checking and into the card, so neither
        await self.spend("out", "300", "CARD PAYMENT", pfc=("LOAN_PAYMENTS", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"))
        await self.spend("in", "-300", "Payment received", account="card", on=date(2026, 12, 12), pfc=("INCOME", "INCOME_OTHER_INCOME"))
        await self.spend("old", "75", on=date(2026, 11, 30))
        r = await self.call("GET", "/sankey?month=2026-12")
        self.assertEqual((r["total_income"], r["total_spending"]), (2000, 300))
        links = {(x["source"], x["target"]): x["value"] for x in r["links"]}
        self.assertEqual(links, {("Paychecks", "Income"): 2000, ("Income", "Food"): 300, ("Food", "Groceries"): 300,
                                 ("Income", "Savings / Unspent"): 1700})


class Month(DatabaseCase):
    """Where a month goes, from the accounts up."""

    async def test_from_streams_and_spending(self):
        today = date(2026, 12, 15)
        await self.bank("bank", ("chk", "depository", "checking", "1000"), ("card", "credit", "credit card", "50"))

        def stream(id, amount, due, detailed, direction="outflow", ids=()):
            return RecurringStream(
                stream_id=id, account_id="chk", item_id="bank", direction=direction, description=id, frequency="MONTHLY",
                average_amount=D(amount), last_amount=D(amount), predicted_next_date=due, last_date=date(2026, 11, 20),
                is_active=True, category_primary=detailed.rsplit("_", 1)[0], category_detailed=detailed, transaction_ids=list(ids))
        self.session.add_all([
            stream("Payroll", "-3000", date(2026, 12, 20), "INCOME_WAGES", "inflow"),
            stream("Gym", "50", date(2026, 12, 21), "PERSONAL_CARE_GYM", ids=["gym"]),
            stream("Home loan", "1200", date(2026, 12, 22), "LOAN_PAYMENTS_MORTGAGE_PAYMENT"),
        ])
        for i, (month, spent) in enumerate(((9, "100"), (10, "400"), (11, "150"))):
            await self.spend(f"m{i}", spent, on=date(2026, month, 9))
        await self.spend("gym", "50", "Gym", on=date(2026, 11, 20))
        await self.spend("rent", "900", "Water", on=date(2026, 11, 3), pfc=("RENT_AND_UTILITIES", "RENT_AND_UTILITIES_WATER"))
        await self.spend("swipe", "700", on=date(2026, 11, 3), account="card")
        m = (await build_roadmap(self.session, today, 24)).month
        self.assertEqual((m.income, m.bills, m.debt, m.everyday, m.left), (3000, 50, 1200, 150, 1600))


class Sync(DatabaseCase):
    """The same page from Plaid twice."""

    async def run_sync(self, amount):
        row = lambda d: NS(to_dict=lambda: d, **d)  # noqa: E731
        page = NS(
            accounts=[row({"account_id": "chk", "name": "Checking", "type": "depository", "subtype": "checking"})],
            added=[row({"transaction_id": "t", "account_id": "chk", "amount": amount, "date": date(2026, 12, 3),
                        "name": "COSTCO", "personal_finance_category": {"primary": "TRAVEL", "detailed": "TRAVEL_X"}})],
            modified=[], removed=[], next_cursor="c1", has_more=False,
        )
        with patch.object(sync, "get_plaid_client", lambda: NS(transactions_sync=lambda _: page)), \
             patch.object(sync.enrich, "store_balances", self._nothing):
            item = await self.session.get(Item, "bank")
            await sync.sync_item(self.session, item, full=False)
            await self.session.commit()

    async def _nothing(self, *_):
        pass

    async def test_again_changes_nothing_but_what_changed(self):
        await self.bank()
        (await self.session.get(Account, "chk")).nickname = "Mine"
        await self.run_sync(10.0)
        await self.call("PUT", "/transactions/t/category", {"category_primary": "MEDICAL"})
        await self.run_sync(12.5)
        self.session.expire_all()
        self.assertEqual(await self.session.scalar(select(func.count()).select_from(Transaction)), 1)
        r = (await self.call("GET", "/transactions"))["transactions"][0]
        self.assertEqual((r["amount"], r["category_primary"], r["pfc_primary"]), (12.5, "MEDICAL", "TRAVEL"))
        self.assertEqual((await self.session.get(Account, "chk", populate_existing=True)).nickname, "Mine")


class Unlink(DatabaseCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.bank()
        await self.bank("other", ("oth", "depository", "checking", "5"), name="Other Bank")
        await self.spend("t", "10")
        await self.spend("o", "10", account="oth", item="other")

    async def remove(self, item_id, error=None, status=204):
        sent = []

        def item_remove(request):
            sent.append(request.access_token)
            if error:
                raise _refusal(error)
        with patch("app.routers.link.get_plaid_client", lambda: NS(item_remove=item_remove)):
            await self.call("DELETE", f"/link/{item_id}", status=status)
        return sent

    async def left(self):
        self.session.expire_all()
        return set((await self.session.scalars(select(Transaction.transaction_id))).all())

    async def test_removes_that_bank_only_here_and_at_plaid(self):
        self.assertEqual(await self.call("GET", "/link/bank"),
                         {"institution_name": "Test Bank", "accounts": ["chk"], "transactions": 1, "since": "2026-12-10"})
        self.assertEqual(await self.remove("bank"), ["token-bank"])
        self.assertEqual(await self.left(), {"o"})
        self.assertEqual([i["item_id"] for i in await self.call("GET", "/items")], ["other"])

    async def test_nothing_is_deleted_when_plaid_refuses(self):
        await self.remove("bank", "INTERNAL_SERVER_ERROR", 502)
        self.assertEqual(await self.left(), {"t", "o"})

    async def test_one_plaid_already_forgot_can_go(self):
        await self.remove("bank", "ITEM_NOT_FOUND")
        self.assertEqual(await self.left(), {"o"})

    async def test_someone_elses_bank_is_not_there(self):
        other = await users.get_or_create(self.session, "someone@example.com")
        await users.unlock(self.session, other)
        with tenancy.as_user(other.id):
            self.session.add(Item(item_id="theirs", access_token="secret"))
            await self.session.commit()
        await self.call("GET", "/link/theirs", status=404)
        self.assertEqual(await self.remove("theirs", status=404), [])
        with tenancy.as_system():
            self.assertEqual(await self.session.scalar(select(func.count()).select_from(Item)), 3)


def _refusal(code):
    e = plaid.ApiException(status=400, reason="refused")
    e.body = json.dumps({"error_code": code, "error_message": "refused"})
    return e
