"""Monthly budgets, and an alert as each one fills up.

A budget limits one spending group or one item in it, as the cash-flow chart
names them, for the calendar month. What counts is what the chart counts:
spending from the user's own accounts, moves between them left out. Refunds
are not netted off, as they are not on the chart; pending charges count, so
a budget is current the moment a card is swiped.

After each sync, a budget that has reached another of LEVELS is pushed to the
user's ntfy topic: one notification for the highest level reached, however
many were passed. The level told is kept on the budget with its month, so
each goes out once a month; a failed push is not kept, so the next sync tries
again.
"""
from __future__ import annotations

import calendar
import logging
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..config import get_settings
from ..models import Account, Budget, Transaction, User
from ..schemas import (
    AlertSettings,
    BudgetCharge,
    BudgetOut,
    BudgetsResponse,
    CategoryGroup,
    CategoryItem,
)
from . import notify
from .bills import clean_name
from .groups import _DETAILED, _PRIMARY, GROUPS, group_of
from .sankey import _effective, own_flows

log = logging.getLogger("hench.budgets")

ZERO = Decimal("0")
CENT = Decimal("0.01")
# Own-account transfers are paired across a few days; load that much before
# the month so one straddling its start is still recognised.
_PAIR_SLACK = timedelta(days=10)
# Percent of a budget spent that is worth a notification.
LEVELS = (50, 75, 85, 90, 95, 100, 125, 150, 200)


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _months_back(d: date, n: int) -> date:
    """The first of the month n months before d's."""
    y, m = d.year, d.month - n
    while m < 1:
        y, m = y - 1, m + 12
    return date(y, m, 1)


def _label(t: Transaction) -> str:
    return t.merchant_name or clean_name(t.name or "") or "Unknown"


def budget_name(b: Budget) -> str:
    return b.item or b.group


def _matches(b: Budget, key: tuple[str, str]) -> bool:
    return key[0] == b.group and (b.item is None or key[1] == b.item)


async def _spending(
    session: AsyncSession, start: date, today: date
) -> list[tuple[Transaction, tuple[str, str]]]:
    """Spending from start to today, each with its (group, item)."""
    accounts = (await session.scalars(select(Account))).all()
    txns = (
        await session.scalars(
            select(Transaction)
            .where(Transaction.date >= start - _PAIR_SLACK, Transaction.date <= today)
            .options(selectinload(Transaction.override))
        )
    ).all()
    kept, _ = own_flows(list(txns), list(accounts))
    out = []
    for t in kept:
        if t.date < start or Decimal(t.amount) <= 0:
            continue
        out.append((t, group_of(*_effective(t))))
    return out


def _q(x: Decimal) -> Decimal:
    return x.quantize(CENT)


def alert_settings(user: User) -> AlertSettings:
    if not notify.available():
        return AlertSettings(available=False, enabled=False)
    server = notify.public_server()
    topic = notify.topic_for(user)
    return AlertSettings(
        available=True,
        enabled=user.alerts_enabled,
        server=server,
        topic=topic,
        subscribe_url=f"{server}/{topic}",
    )


async def build_budgets(session: AsyncSession, user: User, today: date) -> BudgetsResponse:
    start = _month_start(today)
    history_start = _months_back(today, 3)
    spending = await _spending(session, history_start, today)
    budgets = (await session.scalars(select(Budget).order_by(Budget.group, Budget.item.nulls_first()))).all()

    # Averages over the last three full months, for choosing an amount.
    per_item: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
    per_group: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for t, key in spending:
        if t.date < start:
            per_item[key] += Decimal(t.amount)
            per_group[key[0]] += Decimal(t.amount)
    items_by_group: dict[str, set[str]] = defaultdict(set)
    for g, i in list(_DETAILED.values()) + list(_PRIMARY.values()):
        items_by_group[g].add(i)
    for g, i in per_item:
        items_by_group[g].add(i)
    order = GROUPS + sorted(set(items_by_group) - set(GROUPS))
    categories = [
        CategoryGroup(
            group=g,
            average=_q(per_group[g] / 3),
            items=sorted(
                (CategoryItem(item=i, average=_q(per_item[(g, i)] / 3)) for i in items_by_group[g]),
                key=lambda c: (-c.average, c.item),
            ),
        )
        for g in order
        if g in items_by_group
    ]

    days = calendar.monthrange(today.year, today.month)[1]
    this_month = [(t, k) for t, k in spending if t.date >= start]
    out = []
    for b in budgets:
        charges = [t for t, k in this_month if _matches(b, k)]
        spent = sum((Decimal(t.amount) for t in charges), ZERO)
        charges.sort(key=lambda t: -Decimal(t.amount))
        out.append(
            BudgetOut(
                id=b.id,
                group=b.group,
                item=b.item,
                name=budget_name(b),
                amount=b.amount,
                spent=_q(spent),
                remaining=_q(b.amount - spent),
                pace=_q(b.amount * today.day / days),
                charges=[
                    BudgetCharge(
                        transaction_id=t.transaction_id,
                        date=t.date,
                        name=_label(t),
                        amount=Decimal(t.amount),
                        pending=t.pending,
                    )
                    for t in charges[:8]
                ],
            )
        )
    # A group's budget already covers its items' budgets, so the total counts
    # an item only when its group has none.
    whole = {b.group for b in budgets if b.item is None}
    counted = [o for o in out if o.item is None or o.group not in whole]
    return BudgetsResponse(
        month=f"{today:%Y-%m}",
        days_in_month=days,
        day=today.day,
        budgets=out,
        total_amount=sum((o.amount for o in counted), ZERO),
        total_spent=sum((o.spent for o in counted), ZERO),
        categories=categories,
        alerts=alert_settings(user),
    )


def _money(x: Decimal) -> str:
    """Whole dollars, or cents when there is less than one."""
    return f"${x:,.2f}" if ZERO < x < 1 else f"${x:,.0f}"


def level_reached(spent: Decimal, amount: Decimal) -> int:
    """The highest of LEVELS that spending has reached, 0 below the first."""
    return max((n for n in LEVELS if spent * 100 >= amount * n), default=0)


def message(name: str, spent: Decimal, amount: Decimal, today: date) -> tuple[str, str, int, list[str]]:
    """Title, body, priority and tags for a budget that reached a level."""
    pct = int(spent * 100 / amount)
    days = calendar.monthrange(today.year, today.month)[1] - today.day
    to_go = f"{days} day{'' if days == 1 else 's'} to go" if days else "today the last day"
    left = amount - spent
    if left < 0:
        money, priority, tag = f"{_money(-left)} over", 4, "rotating_light"
    else:
        money, priority, tag = f"{_money(left)} left", 4 if pct >= 85 else 3, "warning" if pct >= 85 else "moneybag"
    return (
        f"{name}: {pct}% spent",
        f"{name} spending is at {pct}% for the month, {money} with {to_go}.",
        priority,
        [tag],
    )


async def _spent(session: AsyncSession, budgets: list[Budget], today: date) -> dict[int, Decimal]:
    """What has gone against each budget this month, by budget id."""
    this_month = await _spending(session, _month_start(today), today)
    return {
        b.id: sum((Decimal(t.amount) for t, k in this_month if _matches(b, k)), ZERO) for b in budgets
    }


async def mark_level(session: AsyncSession, budget: Budget, today: date) -> None:
    """Take a budget just added or changed as told about where it stands: the
    page shows that, so only the next level up is news."""
    spent = (await _spent(session, [budget], today))[budget.id]
    budget.alerted_month = _month_start(today)
    budget.alerted_pct = level_reached(spent, budget.amount)


async def alert_levels(session: AsyncSession, user: User, today: date) -> int:
    """Push each budget that has reached a new level since it was last looked
    at; returns how many went out. Runs in the user's scope; the caller
    commits. With alerts off the levels are still kept, so turning them on
    does not bring a backlog."""
    budgets = (await session.scalars(select(Budget).order_by(Budget.id))).all()
    if not budgets:
        return 0
    on = user.alerts_enabled and notify.available()
    app = get_settings().app_url
    click = f"{app.rstrip('/')}/?view=budgets" if app else None
    month = _month_start(today)
    spent = await _spent(session, budgets, today)
    sent = 0
    for b in budgets:
        told = b.alerted_pct if b.alerted_month == month else 0
        level = level_reached(spent[b.id], b.amount)
        if level <= told:
            continue
        if on:
            title, body, priority, tags = message(budget_name(b), spent[b.id], b.amount, today)
            try:
                await notify.send(user, title, body, priority=priority, tags=tags, click=click)
                sent += 1
            except notify.NotifyError:
                # Not marked, so the next check tries again.
                log.exception("budget alert for user=%s budget=%s failed", user.id, b.id)
                continue
        b.alerted_month, b.alerted_pct = month, level
    log.info("budget alerts user=%s: %d budgets, %d sent", user.id, len(budgets), sent)
    return sent
