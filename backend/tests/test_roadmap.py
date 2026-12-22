"""The month-by-month walk behind the Roadmap tab."""
import unittest
from datetime import date
from decimal import Decimal as D

from app.services.roadmap import Debt, cleared, month_ends, project

TODAY = date(2027, 1, 31)  # so the month under way adds no interest


def debt(ref="a", balance="1000", rate="12", pay="100", n=13, **kw):
    return Debt(ref_id=ref, balance=D(balance), rate=None if rate is None else D(rate),
                payments=[D(0)] + [D(pay)] * (n - 1), **kw)


class Project(unittest.TestCase):
    def setUp(self):
        self.ends = month_ends(TODAY, 12)

    def walk(self, *debts, **kw):
        return project(list(debts), TODAY, self.ends, **kw)

    def test_month_ends(self):
        self.assertEqual(month_ends(date(2026, 12, 22), 2),
                         [date(2026, 12, 31), date(2027, 1, 31), date(2027, 2, 28)])

    def test_interest_then_payment(self):
        w = self.walk(debt())
        self.assertEqual(w.balances["a"][:4], [D(1000), D(1000), D("910.00"), D("819.10")])

    def test_never_below_zero(self):
        self.assertEqual(self.walk(debt(balance="150")).balances["a"][-1], 0)

    def test_payment_below_interest_grows(self):
        self.assertGreater(self.walk(debt(rate="30", pay="10")).balances["a"][-1], 1000)

    def test_paid_in_full_carries_and_frees_nothing(self):
        full = debt("f", balance="900", pay="300", charges=[D(0)] + [D(50)] * 12, full=True)
        alone, both = self.walk(debt()), self.walk(debt(), full)
        self.assertEqual(both.balances["f"][2:], [D(0)] * 12)
        self.assertEqual(both.interest["f"], 0)
        self.assertEqual(both.balances["a"], alone.balances["a"])

    def test_recurring_charges_are_added(self):
        w = self.walk(debt(rate="0", charges=[D(0)] + [D(40)] * 12))
        self.assertEqual(w.balances["a"][2], D(940))

    def test_cleared_payment_rolls_to_highest_rate(self):
        small, low, high = (debt("s", "100", "0"), debt("l", "5000", "5"), debt("h", "5000", "25"))
        rolled = self.walk(small, low, high).balances
        kept = self.walk(small, low, high, roll=False).balances
        self.assertLess(rolled["h"][-1], kept["h"][-1])
        self.assertEqual(rolled["l"], kept["l"])

    def test_once_and_extra(self):
        w = self.walk(debt(rate="0"), once=D(200), extra=D(50))
        self.assertEqual(w.balances["a"][1:3], [D(800), D(650)])

    def test_extra_spills_to_the_next_debt(self):
        w = self.walk(debt("a", "100", "20", "0"), debt("b", "500", "10", "0"), once=D(300))
        self.assertEqual((w.balances["a"][1], w.balances["b"][1]), (0, D(300)))

    def test_promo_then_regular_rate(self):
        w = self.walk(debt(promo_rate=D(0), promo_ends=date(2027, 3, 31), pay="0"))
        self.assertEqual(w.balances["a"][3], 1000)
        self.assertEqual(w.balances["a"][4], D("1010.00"))

    def test_deferred_interest_is_charged_back(self):
        w = self.walk(debt(promo_rate=D(0), promo_ends=date(2027, 3, 31), pay="0", deferred=True))
        # Two months waived at 1%, then a month on the new balance.
        self.assertEqual(w.balances["a"][4], D("1030.20"))

    def test_deferred_promo_at_risk_is_paid_before_a_higher_rate(self):
        risk = debt("r", "1000", "12", "10", promo_rate=D(0), promo_ends=date(2027, 6, 30), deferred=True)
        w = self.walk(risk, debt("h", "1000", "25", "10"), once=D(400))
        self.assertEqual(w.balances["r"][1], D(600))

    def test_deferred_promo_on_track_does_not_jump_the_queue(self):
        # Due on the end date itself, inside a month that ends after it.
        safe = debt("s", "400", "20", promo_rate=D(0), promo_ends=date(2027, 5, 18),
                    deferred=True, in_promo=[D(0)] + [D(100)] * 4)
        w = self.walk(safe, debt("h", "1000", "25", "10"), once=D(200))
        self.assertEqual((w.balances["s"][1], w.balances["h"][1]), (D(400), D(800)))

    def test_unknown_rate_adds_no_interest(self):
        self.assertEqual(self.walk(debt(rate=None)).interest["a"], 0)

    def test_cleared_means_to_stay(self):
        self.assertEqual(cleared([D(5), D(0), D(3), D(0), D(0)]), 3)
        self.assertEqual(cleared([D(0), D(0)]), 0)
        self.assertIsNone(cleared([D(5), D(0), D(3)]))


if __name__ == "__main__":
    unittest.main()
