"""Which category wins, and the rules that set it."""
import unittest
from types import SimpleNamespace as NS

from sqlalchemy import text

from app.db import _asyncpg_url
from app.services.budgets import _spending
from app.services.groups import choices, place_of
from app.services.rules import CompiledRule, categorize
from app.services.sankey import effective

from .support import DatabaseCase, date

SHOP = ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_SUPERSTORES")
FOOD = ("FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES")


def rule(pattern, primary="X", detailed=None, kind="contains"):
    return CompiledRule(pattern, kind, primary, detailed, 100)


class Categorize(unittest.TestCase):
    def of(self, *rules, merchant="Costco", name="COSTCO WHSE 12"):
        return categorize(list(rules), merchant_name=merchant, name=name, pfc_primary=SHOP[0], pfc_detailed=SHOP[1])

    def test_plaid_when_nothing_matches(self):
        self.assertEqual(self.of(), SHOP)
        self.assertEqual(self.of(rule("target")), SHOP)
        self.assertEqual(self.of(rule("costco"), merchant=None, name=None), SHOP)

    def test_first_match_wins_in_either_name_whatever_the_case(self):
        self.assertEqual(self.of(rule("whse", "A", "A_1"), rule("costco", "B")), ("A", "A_1"))

    def test_a_pattern_is_plain_text_unless_a_regex(self):
        self.assertEqual(self.of(rule("c.stco")), SHOP)
        self.assertEqual(self.of(rule("^c.stco", kind="regex")), ("X", None))


class Effective(unittest.TestCase):
    def of(self, stored=(None, None), override=None):
        return effective(NS(
            override=override and NS(category_primary=override[0], category_detailed=override[1]),
            category_primary=stored[0], category_detailed=stored[1], pfc_primary=SHOP[0], pfc_detailed=SHOP[1],
        ))

    def test_correction_then_rule_then_plaid(self):
        self.assertEqual(self.of(), SHOP)
        self.assertEqual(self.of(FOOD), FOOD)
        self.assertEqual(self.of(FOOD, ("TRAVEL", None)), ("TRAVEL", "TRAVEL"))

    def test_plaids_detail_does_not_outlive_its_primary(self):
        self.assertEqual(self.of(("TRAVEL", None)), ("TRAVEL", "TRAVEL"))
        self.assertEqual(self.of((SHOP[0], None)), SHOP)


class Choices(unittest.TestCase):
    def test_what_is_picked_is_what_is_shown(self):
        mine = ("Kids", "Kids")
        for group, items in choices({mine, FOOD}):
            for item, primary, detailed in items:
                self.assertEqual(place_of(primary, detailed or primary), (group, item))
        self.assertIn(("Kids", "Kids", None), dict(choices({mine}))["Misc."])

    def test_money_in(self):
        self.assertEqual(place_of("INCOME", "INCOME_OTHER_INCOME", "ACME PAYROLL")[1], "Paychecks")
        self.assertEqual(place_of("TRANSFER_IN", "TRANSFER_IN_DEPOSIT")[1], "Transfers In")


class Url(unittest.TestCase):
    def test_every_form_gets_the_async_driver(self):
        for url in ("postgres://u:p@h/d", "postgresql://u:p@h/d", "postgresql+asyncpg://u:p@h/d"):
            self.assertEqual(_asyncpg_url(url), "postgresql+asyncpg://u:p@h/d")


class Rules(DatabaseCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.bank()
        await self.spend("a", "50", "COSTCO WHSE 12")
        await self.spend("b", "20", "COSTCO GAS", on=date(2024, 1, 5))
        await self.spend("c", "9", "Corner Shop")
        await self.call("PUT", "/transactions/b/category", {"category_primary": "TRANSPORTATION"})

    async def test_filter_uses_the_category_shown(self):
        await self.call("POST", "/rules", {"pattern": "corner", "category_primary": "MEDICAL"}, 201)

        async def ids(query):
            r = await self.call("GET", f"/transactions?{query}")
            self.assertEqual(r["total"], len(r["transactions"]))
            return {t["transaction_id"] for t in r["transactions"]}
        self.assertEqual(await ids("group=Shopping"), {"a"})
        self.assertEqual(await ids("group=Transportation"), {"b"})
        self.assertEqual(await ids("category=Medical"), {"c"})
        self.assertEqual(await ids("category=Medical&search=costco"), set())

    async def test_groceries_can_be_picked(self):
        groups = {g["group"]: g["items"] for g in await self.call("GET", "/categories")}
        labels = [i["label"] for items in groups.values() for i in items]
        self.assertEqual(len(labels), len(set(labels)))
        pick = next(i for i in groups["Food"] if i.pop("label") == "Groceries")
        await self.call("PUT", "/transactions/a/category", pick)
        await self.call("POST", "/rules", {"pattern": "corner"} | pick, 201)
        rows = (await self.call("GET", "/transactions?category=Groceries"))["transactions"]
        self.assertEqual({(t["transaction_id"], t["category_label"]) for t in rows}, {("a", "Groceries"), ("c", "Groceries")})
        chart = await self.call("GET", "/sankey?month=2026-12")
        self.assertIn(("Food", "Groceries", 59.0), [(k["source"], k["target"], k["value"]) for k in chart["links"]])

    async def test_a_rule_reaches_the_past_and_leaves_corrections(self):
        body = {"pattern": " costco ", "category_primary": FOOD[0], "category_detailed": FOOD[1]}
        self.assertEqual(await self.call("POST", "/rules/matches", body),
                         {"total": 2, "corrected": 1, "names": ["COSTCO WHSE 12", "COSTCO GAS"]})
        self.assertEqual((await self.categories())["a"], SHOP)  # looking changes nothing
        made = await self.call("POST", "/rules", body, 201)
        self.assertEqual((made["changed"], made["rules"][0]["count"]), (2, 2))
        now = await self.categories()
        self.assertEqual((now["a"], now["b"][0], now["c"]), (FOOD, "TRANSPORTATION", SHOP))
        # Undoing the correction shows the rule's category, not Plaid's
        await self.call("DELETE", "/transactions/b/category")
        self.assertEqual((await self.categories())["b"], FOOD)

        gone = await self.call("DELETE", f"/rules/{made['rules'][0]['id']}")
        self.assertEqual((gone["rules"], gone["changed"]), ([], 2))
        self.assertEqual((await self.categories())["a"], SHOP)

    async def test_the_newest_rule_wins_and_replaces_its_own_pattern(self):
        for primary in ("TRAVEL", "MEDICAL"):
            made = await self.call("POST", "/rules", {"pattern": "costco whse", "category_primary": primary}, 201)
        self.assertEqual(len(made["rules"]), 1)
        made = await self.call("POST", "/rules", {"pattern": "costco", "category_primary": "TRAVEL"}, 201)
        self.assertEqual([(r["pattern"], r["count"]) for r in made["rules"]], [("costco", 2), ("costco whse", 0)])
        self.assertEqual((await self.categories())["a"], ("TRAVEL", "TRAVEL"))

    async def test_budgets_and_chart_follow_a_rule_without_a_detail(self):
        await self.call("POST", "/rules", {"pattern": "costco", "category_primary": "TRAVEL"}, 201)
        found = await _spending(self.session, date(2026, 12, 1), date(2026, 12, 31))
        self.assertEqual({t.transaction_id: k for t, k in found}["a"], ("Misc.", "Travel"))
        chart = await self.call("GET", "/sankey?month=2026-12")
        self.assertIn("Travel", [n["name"] for n in chart["nodes"]])

    async def test_bad_rules_are_refused(self):
        for bad in ({"pattern": "  "}, {"pattern": "a("}, {"pattern": "x" * 201}):
            await self.call("POST", "/rules", {"match_type": "regex", "category_primary": "TRAVEL"} | bad, 422)
        await self.call("DELETE", "/rules/99", status=404)

    async def test_patterns_are_encrypted(self):
        await self.call("POST", "/rules", {"pattern": "costco", "category_primary": "TRAVEL"}, 201)
        stored = await self.session.scalar(text("SELECT pattern FROM rules"))
        self.assertTrue(stored.startswith("hx1:"))

    async def test_unsure_only_while_plaids_guess_is_shown(self):
        await self.spend("d", "5", "Mystery", pfc_confidence="LOW")
        async def unsure():
            return {t["transaction_id"] for t in (await self.call("GET", "/transactions"))["transactions"] if t["is_unsure"]}
        self.assertEqual(await unsure(), {"d"})
        await self.call("PUT", "/transactions/d/category", {"category_primary": "TRAVEL"})
        self.assertEqual(await unsure(), set())
