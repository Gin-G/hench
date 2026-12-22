"""Which budget alerts go out, and what they say."""
import unittest
from datetime import date
from decimal import Decimal as D

from app.services.budgets import level_reached, message


class Levels(unittest.TestCase):
    def test_highest_level_reached(self):
        for spent, level in (("0", 0), ("199.99", 0), ("200", 50), ("299", 50), ("300", 75), ("341", 85),
                             ("360", 90), ("380", 95), ("399.99", 95), ("400", 100), ("499", 100), ("500", 125)):
            self.assertEqual(level_reached(D(spent), D(400)), level, spent)


class Message(unittest.TestCase):
    def test_halfway(self):
        title, body, priority, _ = message("Groceries", D(200), D(400), date(2027, 1, 17))
        self.assertEqual(title, "Groceries: 50% spent")
        self.assertEqual(body, "Groceries spending is at 50% for the month, $200 left with 14 days to go.")
        self.assertEqual(priority, 3)

    def test_over(self):
        _, body, priority, _ = message("Groceries", D(440), D(400), date(2027, 1, 30))
        self.assertEqual(body, "Groceries spending is at 110% for the month, $40 over with 1 day to go.")
        self.assertEqual(priority, 4)

    def test_last_day(self):
        self.assertIn("$20 left with today the last day.", message("Fuel", D(380), D(400), date(2027, 1, 31))[1])


if __name__ == "__main__":
    unittest.main()
