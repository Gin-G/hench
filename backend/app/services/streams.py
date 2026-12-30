"""Recurring streams Plaid no longer reports, but which are still real.

After a bank is linked again, Plaid finds recurring payments afresh from the
few months of history the new Item holds, and can miss one the old Item had
known for months. services.relink keeps those rather than losing a payment
from the plan. Plaid never updates them, so each sync does it here:

* one Plaid has since detected gives way to Plaid's own, handing over the
  user's settings and planned amounts, so it is not counted twice;
* otherwise its dates follow the transactions seen on its account;
* once a payment is well overdue it is taken to have stopped.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Holding, PlannedPayment, RecurringStream, Transaction
from .schedule import PLAID_FREQUENCIES, advance

log = logging.getLogger("hench.streams")

# Stream columns only the user writes; sync never touches them.
SETTINGS = ("hidden", "not_duplicate", "commitment")


def has_settings(stream: RecurringStream) -> bool:
    return any(getattr(stream, c) not in (None, False) for c in SETTINGS)


def stream_key(text: str | None) -> str:
    """A description without the words that change each time: dates,
    transaction numbers and the like, which all carry a digit."""
    words = (text or "").lower().split()
    return " ".join(w for w in words if not any(c.isdigit() for c in w))


def _off(amount: Decimal | None, usual: Decimal | None) -> Decimal:
    """How far an amount is from the usual one, as a fraction of it."""
    if amount is None or not usual:
        return Decimal(0)
    return abs(amount - usual) / abs(usual)


def take_partner(
    stream: RecurringStream, account_id: str, candidates: list[RecurringStream]
) -> RecurringStream | None:
    """The candidate that is ``stream`` seen again on ``account_id``, removed
    from the list so it stands for one stream only. Of several with the same
    name (two loans at one lender), the closest in amount."""
    same = [
        c
        for c in candidates
        if c.account_id == account_id
        and c.direction == stream.direction
        and stream_key(c.description) == stream_key(stream.description)
    ]
    if not same:
        return None
    partner = min(same, key=lambda c: _off(c.average_amount, stream.average_amount))
    candidates.remove(partner)
    return partner


async def hand_over(
    session: AsyncSession, old: RecurringStream, new: RecurringStream
) -> None:
    """Move the user's settings and planned amounts from ``old`` to ``new``."""
    if has_settings(old):
        for c in SETTINGS:
            setattr(new, c, getattr(old, c))
    for debt in (
        await session.scalars(select(Holding).where(Holding.stream_id == old.stream_id))
    ).all():
        debt.stream_id = new.stream_id
    taken = set(
        (
            await session.scalars(
                select(PlannedPayment.due_date).where(PlannedPayment.stream_id == new.stream_id)
            )
        ).all()
    )
    for plan in (
        await session.scalars(
            select(PlannedPayment).where(PlannedPayment.stream_id == old.stream_id)
        )
    ).all():
        if plan.due_date in taken:
            await session.delete(plan)
        else:
            plan.stream_id = new.stream_id
    await session.flush()


async def follow_transactions(
    session: AsyncSession, stream: RecurringStream, today: date
) -> None:
    """Bring one stream's dates up to its latest transaction, or retire it."""
    sign = Transaction.amount < 0 if stream.direction == "inflow" else Transaction.amount > 0
    key = stream_key(stream.description)
    # Names are encrypted, so matched here rather than in SQL.
    seen = [
        t
        for t in (
            await session.scalars(
                select(Transaction)
                .where(
                    Transaction.account_id == stream.account_id,
                    Transaction.pending.is_(False),
                    sign,
                )
                .order_by(Transaction.date)
            )
        ).all()
        if key
        and stream_key(t.name) == key
        and _off(t.amount, stream.average_amount) <= Decimal("0.5")
    ]
    if seen:
        stream.transaction_ids = [t.transaction_id for t in seen]
        stream.last_date = seen[-1].date
        stream.last_amount = seen[-1].amount
    if stream.last_date is None:
        return
    frequency = "semi_monthly" if stream.frequency == "SEMI_MONTHLY" else (
        PLAID_FREQUENCIES.get(stream.frequency or "")
    )
    due = advance(stream.last_date, frequency) if frequency else None
    if due is None:
        # No pattern to project; leave Plaid's last prediction to go stale.
        return
    stream.predicted_next_date = due
    grace = max(timedelta(days=7), (due - stream.last_date) / 2)
    if today > due + grace:
        stream.is_active = False


async def tend_undetected(
    session: AsyncSession, item_id: str, detected: set[str], before: set[str], today: date
) -> None:
    """After a refresh: look after the Item's streams Plaid did not return.

    ``detected`` are the ids it did return, ``before`` those already stored.
    Only a stream that is new this time can take over from a kept one."""
    rows = (
        await session.scalars(
            select(RecurringStream)
            .where(RecurringStream.item_id == item_id)
            .execution_options(populate_existing=True)
        )
    ).all()
    fresh = [s for s in rows if s.stream_id in detected - before]
    for stream in rows:
        if stream.stream_id in detected:
            continue
        partner = take_partner(stream, stream.account_id, fresh)
        if partner is not None:
            await hand_over(session, stream, partner)
            await session.delete(stream)
            log.info("stream=%s now detected as %s", stream.stream_id, partner.stream_id)
        elif stream.is_active:
            await follow_transactions(session, stream, today)
    await session.flush()
