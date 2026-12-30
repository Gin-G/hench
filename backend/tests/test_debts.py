"""Everything owed in one list, wherever it is known from."""
from datetime import date, timedelta
from decimal import Decimal as D

from app.models import Account, Bill, Holding, RecurringStream
from app.services.roadmap import build_roadmap
from app.services.streams import hand_over

from .support import DatabaseCase

TODAY = date.today()


class Debts(DatabaseCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.bank("bank", ("chk", "depository", "checking", "1000"), ("card", "credit", "credit card", "500"),
                        ("hers", "depository", "checking", "9"))
        await self.bank("lender", ("linked", "loan", "consumer", "4000"), name="Oakwood Lending")
        (await self.session.get(Account, "hers")).in_plan = False
        for id, amount, kind, account in (
            ("Home Mortgage", "1400", "MORTGAGE_PAYMENT", "chk"), ("Stateside Loans", "200", "STUDENT_LOAN_PAYMENT", "chk"),
            ("Oakwood Lending", "150", "PERSONAL_LOAN_PAYMENT", "chk"), ("Some Card", "30", "CREDIT_CARD_PAYMENT", "chk"),
            ("Her Loan", "99", "CAR_PAYMENT", "hers"),
        ):
            self.stream(id, amount, f"LOAN_PAYMENTS_{kind}", account)
        self.stream("Gym", "40", "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS", "chk")
        await self.session.commit()

    def stream(self, id, amount, detailed, account="chk"):
        s = RecurringStream(
            stream_id=id, account_id=account, item_id="bank", direction="outflow", description=id, frequency="MONTHLY",
            average_amount=D(amount), last_amount=D(amount), predicted_next_date=TODAY + timedelta(days=9),
            last_date=TODAY - timedelta(days=21), is_active=True, transaction_ids=[],
            category_primary="LOAN_PAYMENTS" if detailed.startswith("LOAN") else "PERSONAL_CARE", category_detailed=detailed)
        self.session.add(s)
        return s

    async def owe(self, status=201, **kw):
        body = {"name": "Home loan", "kind": "debt", "category": "mortgage", "value": "250000", "apr": "6.5", "stream_id": "Home Mortgage"}
        return await self.call("POST", "/holdings", body | kw, status)

    async def test_a_loan_with_no_balance_is_asked_about(self):
        r = await self.call("GET", "/debts")
        self.assertEqual({(u["name"], u["category"], u["payment"]) for u in r["unknown"]},
                         {("Home Mortgage", "mortgage", "1400.00"), ("Stateside Loans", "student_loan", "200.00")})
        self.assertEqual({d["ref_id"]: d["stream_id"] for d in r["debts"]}, {"card": None, "linked": "Oakwood Lending"})

    async def test_entering_it_puts_it_in_every_total(self):
        await self.owe()
        self.session.add(Bill(name="Dentist", amount=D(50), frequency="monthly", next_due_date=TODAY, due_day=TODAY.day, balance=D(600), active=True))
        await self.session.commit()
        r = await self.call("GET", "/debts")
        self.assertEqual([u["name"] for u in r["unknown"]], ["Stateside Loans"])
        self.assertEqual(r["total_balance"], "255100.00")
        d = r["debts"][0]
        self.assertEqual((d["source"], d["kind"], d["apr"], d["minimum_payment"]), ("holding", "mortgage", "6.5000", "1400.00"))
        self.assertEqual(r["target"]["name"], "Home loan")
        w = await self.call("GET", "/networth")
        self.assertEqual((w["debts"], w["history"][-1]["debts"]), ("255100.00", "255100.00"))
        self.assertEqual({c["name"]: c["owed"] for c in w["commitments"]}["Home Mortgage"], "250000.00")

    async def test_the_roadmap_pays_it_down(self):
        await self.owe()
        await self.owe(name="College", category="student_loan", value="2000", apr="0", stream_id="Stateside Loans")
        r = await build_roadmap(self.session, TODAY, 24, roll=False)
        lines = {d.name: d for d in r.debts}
        self.assertNotIn("Home loan", lines)
        self.assertEqual((lines["College"].payment, lines["College"].balances[0]), (200, 2000))
        self.assertEqual(lines["College"].balances[2] - lines["College"].balances[3], 200)
        self.assertEqual(lines["linked"].payment, 150)
        self.assertEqual(r.missing, [])

    async def test_editing(self):
        id = (await self.owe())["id"]
        await self.owe(422, name="Twice")
        await self.owe(422, stream_id="nope")
        await self.owe(422, kind="asset", category="home")
        await self.call("PATCH", f"/holdings/{id}", {"value": "249000"})  # as the Net worth tab does
        d = (await self.call("GET", "/debts"))["debts"][0]
        self.assertEqual((d["balance"], d["apr"], d["stream_id"]), ("249000.00", "6.5000", "Home Mortgage"))
        await self.call("PATCH", f"/holdings/{id}", {"stream_id": None, "apr": None})
        r = await self.call("GET", "/debts")
        self.assertEqual((r["debts"][0]["apr"], len(r["unknown"])), (None, 2))

    async def test_follows_a_payment_detected_afresh(self):
        id = (await self.owe())["id"]
        new = self.stream("New", "1400", "LOAN_PAYMENTS_MORTGAGE_PAYMENT")
        await self.session.flush()
        old = await self.session.get(RecurringStream, "Home Mortgage")
        await hand_over(self.session, old, new)
        await self.session.delete(old)
        await self.session.commit()
        self.assertEqual((await self.session.get(Holding, id, populate_existing=True)).stream_id, "New")
