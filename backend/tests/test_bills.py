"""Payments must not drop off the plan: a missing one looks like spare money."""
import unittest
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace as NS

from app.services.bills import _card_payments, _paid_streams

TODAY = date(2026, 12, 21)


def stream(id, name, amount, due, last, txns=()):
    return NS(
        stream_id=id, account_id="chk", description=name, merchant_name=None,
        last_amount=D(amount), average_amount=D(amount), predicted_next_date=due,
        last_date=last, transaction_ids=list(txns),
    )


def txn(id, name, amount, on):
    return NS(
        transaction_id=id, account_id="chk", name=name, merchant_name=None,
        amount=D(amount), date=on,
    )


class FakeSession:
    def __init__(self, txns):
        self.txns = txns

    async def scalars(self, _query):
        return NS(all=lambda: self.txns)


class PaidStreams(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.loan = stream("loan", "Acme Lending", "500.00", date(2026, 12, 26), date(2026, 11, 26))

    async def paid(self, txns, *others):
        streams = [self.loan, *others]
        return await _paid_streams(FakeSession(txns), [self.loan], TODAY, streams)

    async def test_other_lenders_similar_payment_by_name(self):
        # Not yet folded into its own stream, so only the name tells.
        other = stream("other", "Greenfield WEB PAY", "492.50", date(2026, 12, 19), date(2026, 11, 19))
        t = txn("t", "Greenfield WEB PAY", "492.50", date(2026, 12, 19))
        self.assertEqual(await self.paid([t], other), set())

    async def test_other_lenders_payment_by_transaction_id(self):
        other = stream("other", "Greenfield", "500.00", date(2027, 1, 19), date(2026, 12, 19), ["t"])
        t = txn("t", "ACH 123", "500.00", date(2026, 12, 19))
        self.assertEqual(await self.paid([t], other), set())

    async def test_own_payment_by_name_with_changed_amount(self):
        t = txn("t", "ORIG CO NAME:ACME LENDING", "550.00", date(2026, 12, 20))
        self.assertEqual(await self.paid([t]), {"loan"})

    async def test_own_payment_by_amount_with_unknown_name(self):
        t = txn("t", "ACH 123", "500.00", date(2026, 12, 20))
        self.assertEqual(await self.paid([t]), {"loan"})


def card(minimum="70", last="30", balance="2000", due=date(2027, 1, 11), autopay=None,
         full=False, statement=None):
    return NS(
        account_id="card", payment_hidden=False, current_balance=D(balance),
        autopay_amount=autopay, autopay_full=full, nickname="Card", pay_from_account_id=None,
        item=NS(institution_name="Bank"),
        liability=NS(
            minimum_payment_amount=None if minimum is None else D(minimum),
            next_payment_due_date=due, is_overdue=False,
            last_statement_issue_date=date(2026, 12, 14),
            last_payment_amount=D(last), last_payment_date=date(2026, 12, 11),
            last_statement_balance=D(statement or balance),
        ),
    )


class CardPayments(unittest.TestCase):
    def rows(self, account, plans=None):
        out = _card_payments({"card": account}, TODAY, date(2027, 3, 21), None, plans)
        return [(p.due_date, p.amount, p.amount_basis) for p in out]

    def test_minimum_is_projected_every_month(self):
        self.assertEqual(
            self.rows(card()),
            [(date(2027, m, 11), D("70"), "minimum") for m in (1, 2, 3)],
        )

    def test_settled_cycle_still_projects_the_next(self):
        rows = self.rows(card(due=date(2026, 12, 18)))
        self.assertEqual([r[0] for r in rows], [date(2027, m, 18) for m in (1, 2, 3)])

    def test_stops_when_paid_off(self):
        self.assertEqual([r[1] for r in self.rows(card(balance="100"))], [D("70"), D("30")])

    def test_zero_minimum_does_not_hide_a_planned_month(self):
        plans = {"card": [(date(2027, 3, 11), D("200"))]}
        rows = self.rows(card(minimum="0", last="0"), plans)
        self.assertIn((date(2027, 3, 11), D("200"), "planned"), rows)

    def test_full_statement_then_the_rest_next_month(self):
        self.assertEqual(
            self.rows(card(full=True, statement="300", balance="900")),
            [(date(2027, 1, 11), D("300"), "statement"), (date(2027, 2, 11), D("600"), "statement")],
        )

    def test_full_statement_already_paid(self):
        rows = self.rows(card(full=True, statement="300", balance="600", due=date(2026, 12, 18)))
        self.assertEqual(rows, [(date(2027, 1, 18), D("600"), "statement")])

    def test_full_statement_partly_paid(self):
        # 100 of the 300 is paid, and gone from the balance too.
        account = card(full=True, statement="300", balance="200")
        credits = {"card": [(date(2026, 12, 20), D("100"))]}
        out = _card_payments({"card": account}, TODAY, date(2027, 3, 21), credits)
        self.assertEqual([(p.amount, p.paid) for p in out], [(D("200"), False)])

    def test_no_known_amount_projects_nothing_ahead(self):
        self.assertEqual(len(self.rows(card(minimum=None, last="0"))), 1)


if __name__ == "__main__":
    unittest.main()
