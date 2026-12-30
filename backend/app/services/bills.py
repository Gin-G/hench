"""Upcoming payments and outstanding debt, merged across every source.

Three places know about money going out on a date:

* ``Bill`` — entered by hand, for what Plaid cannot see.
* ``Liability`` — card and loan due dates and minimums from /liabilities/get.
* ``RecurringStream`` — outflows Plaid detected in transaction history.

This module folds them into one timeline and one debt list, so the UI never
has to know where a payment came from to sort or total it.
"""
from __future__ import annotations

import math
import re
from datetime import date, timedelta
from decimal import ROUND_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models import Account, Bill, Holding, Item, PlannedPayment, RecurringStream, Transaction
from ..schemas import (
    DebtOut,
    DebtsResponse,
    HoldingOut,
    UnknownDebt,
    UpcomingPayment,
    UpcomingResponse,
)
from .schedule import PLAID_FREQUENCIES, next_on_or_after, occurrences

# Plaid account types that carry debt.
_DEBT_TYPES = {"credit", "loan"}

ZERO = Decimal("0")
CENT = Decimal("0.01")


# ACH descriptions carry the originator's id after the name, e.g.
# "WF Credit Card AUTO PAY PPD ID: 50260000".
_ACH_SUFFIX = re.compile(r"\s+(?:PPD|CCD|WEB|TEL)\s+ID:.*$", re.I)


def clean_name(name: str) -> str:
    return _ACH_SUFFIX.sub("", name).strip() or name


def account_label(account: Account) -> str:
    # A nickname is the user's own name for it, so it goes as-is, without the
    # mask that is only there to tell identically named accounts apart.
    if account.nickname:
        return account.nickname
    name = account.name or account.official_name or "Account"
    return f"{name} ••{account.mask}" if account.mask else name


def pay_from(
    account_id: str | None, accounts: dict[str, Account]
) -> dict[str, str | None]:
    """Where a payment's money leaves, as UpcomingPayment fields.

    A credit card makes it a card charge, paid through that card's own
    payment. Anything else, or no account at all, is cash on the due date.
    """
    account = accounts.get(account_id) if account_id else None
    if account is None:
        return {"pay_from": "cash", "pay_from_account_id": None, "pay_from_name": None}
    return {
        "pay_from": "card" if account.type == "credit" else "cash",
        "pay_from_account_id": account.account_id,
        "pay_from_name": account_label(account),
    }


def effective_due(bill: Bill, today: date) -> date:
    """The due date a bill should be shown with.

    A manual bill stays at its stored date, and so overdue, until it is marked
    paid. An autopay bill pays itself, so a date that has passed is assumed
    paid and the next occurrence is shown instead — without writing that back,
    since a GET should not move data.
    """
    if bill.autopay:
        return next_on_or_after(bill.next_due_date, bill.frequency, today, bill.due_day)
    return bill.next_due_date


def _bill_payments(
    bills: list[Bill], accounts: dict[str, Account], today: date, end: date
) -> list[UpcomingPayment]:
    payments = []
    for bill in bills:
        for due in occurrences(
            effective_due(bill, today), bill.frequency, end, bill.due_day
        ):
            if bill.autopay and due < today:
                # A one-off autopay bill whose date has passed: paid, not due.
                continue
            payments.append(
                UpcomingPayment(
                    source="bill",
                    ref_id=str(bill.id),
                    name=bill.name,
                    due_date=due,
                    amount=bill.amount,
                    autopay=bill.autopay,
                    overdue=due < today,
                    # Only the next occurrence of a synced bill is the biller's
                    # own figure; later ones are projections either way.
                    estimated=bill.due_date_estimated
                    or (bill.source is not None and due != bill.next_due_date),
                    synced_from=bill.source,
                    **pay_from(bill.pay_from_account_id, accounts),
                )
            )
    return payments


# Categories Plaid files a payment received on a card or loan under.
_PAYMENT_CATEGORIES = ("TRANSFER_IN", "LOAN_PAYMENTS", "LOAN_DISBURSEMENTS")

# How long before a statement date a card's payments are looked for, when a
# card reports no statement date at all.
_NO_STATEMENT_LOOKBACK = timedelta(days=35)


def is_card_payment(category: str | None, pfc: str | None, name: str | None) -> bool:
    """Whether a credit on a card is a payment, not a refund."""
    wording = (name or "").lower()
    return (
        category in _PAYMENT_CATEGORIES
        or pfc in _PAYMENT_CATEGORIES
        or "payment" in wording
        or "autopay" in wording
    )


async def _card_credits(
    session: AsyncSession, accounts: dict[str, Account], today: date
) -> dict[str, list[tuple[date, Decimal]]]:
    """Payments posted to each card or loan, newest first, pending included.

    Seen from the card's own side, as credits. Plaid's category for the
    "Payment Received" line varies by bank — a transfer in or a loan payment,
    but Chase's come through as loan disbursements or even income — so the
    payment wording on the line counts too. Refunds are credits as well but
    carry the merchant's name and category, so they are not mistaken for
    payments.
    """
    debt_ids = [a.account_id for a in accounts.values() if a.type in ("credit", "loan")]
    if not debt_ids:
        return {}
    rows = (
        await session.execute(
            select(
                Transaction.account_id,
                Transaction.date,
                Transaction.amount,
                Transaction.category_primary,
                Transaction.pfc_primary,
                Transaction.name,
            )
            .where(
                Transaction.account_id.in_(debt_ids),
                Transaction.amount < 0,
                Transaction.date >= today - timedelta(days=62),
            )
            .order_by(Transaction.date.desc())
        )
    ).all()
    credits: dict[str, list[tuple[date, Decimal]]] = {}
    for account_id, on, amount, category, pfc, name in rows:
        # Names are encrypted, so the wording is checked here, not in SQL.
        if not is_card_payment(category, pfc, name):
            continue
        credits.setdefault(account_id, []).append((on, -Decimal(amount)))
    return credits


def last_paid(
    account: Account,
    credits: dict[str, list[tuple[date, Decimal]]] | None = None,
    before: date | None = None,
) -> Decimal | None:
    """The latest payment a card or loan received, on or before ``before``
    where given: from its own synced transactions, else the bank's figure.
    """
    for on, amount in (credits or {}).get(account.account_id, []):
        if before is None or on <= before:
            return amount
    liability = account.liability
    amount = liability.last_payment_amount if liability else None
    if amount is None or amount <= 0:
        return None
    on = liability.last_payment_date
    if before is not None and on is not None and on > before:
        return None
    return amount


def _usual_payment(
    account: Account, last: Decimal | None
) -> tuple[Decimal | None, str]:
    """What a card or loan payment with no amount chosen for it goes at, and
    why: the full statement or a fixed autopay, else the last amount paid — never less than the
    minimum, which is all the bank asks for and all it pulls without either.
    """
    liability = account.liability
    minimum = liability.minimum_payment_amount if liability else None
    if account.autopay_full:
        statement = liability.last_statement_balance if liability else None
        owed = statement if statement is not None else account.current_balance
        return max(owed or ZERO, minimum or ZERO), "statement"
    if account.autopay_amount is not None:
        return max(account.autopay_amount, minimum or ZERO), "autopay"
    if last is not None and last >= (minimum or ZERO):
        return last, "last"
    return minimum, "minimum"


def planned_payment(account: Account) -> Decimal | None:
    """What a card or loan is planned to be paid in a month with no amount
    chosen for it: a fixed autopay, else the last amount paid, never less
    than the minimum.
    """
    return _usual_payment(account, last_paid(account))[0]


# How far apart the due date an amount was chosen for and the payment's own
# can be and still be the same payment: Plaid moves a date by a day or two
# from one statement or prediction to the next.
_MONTHLY_DRIFT = 10
_SHORT_DRIFT = 2


def plan_drift(frequency: str | None) -> int:
    """Days either side of a chosen amount's due date it still applies to.

    Kept under half the time between payments, so it can never apply to two.
    """
    if frequency in (None, "MONTHLY", "ANNUALLY", "UNKNOWN"):
        return _MONTHLY_DRIFT
    return _SHORT_DRIFT


def _chosen(
    plans: list[tuple[date, Decimal]], due: date, drift: int
) -> Decimal | None:
    """The amount chosen for the payment due on ``due``, if any."""
    near = [(abs((on - due).days), amount) for on, amount in plans]
    near = [x for x in near if x[0] <= drift]
    return min(near, key=lambda x: x[0])[1] if near else None


def stream_amount(stream: RecurringStream) -> tuple[Decimal | None, str]:
    """What a detected payment with no amount chosen for it goes at, and why.

    A loan payment goes at the last amount paid, which is what a lender's
    autopay pulls; anything else at Plaid's average.
    """
    if _is_loan_payment(stream) and stream.last_amount is not None:
        return stream.last_amount, "last"
    return stream.average_amount, "average"


async def _plans(
    session: AsyncSession, today: date
) -> tuple[dict[str, list[tuple[date, Decimal]]], dict[str, list[tuple[date, Decimal]]]]:
    """Chosen payment amounts still in play, by account and by stream."""
    rows = (
        await session.scalars(
            select(PlannedPayment).where(
                PlannedPayment.due_date >= today - timedelta(days=62)
            )
        )
    ).all()
    by_account: dict[str, list[tuple[date, Decimal]]] = {}
    by_stream: dict[str, list[tuple[date, Decimal]]] = {}
    for row in rows:
        if row.account_id is not None:
            by_account.setdefault(row.account_id, []).append((row.due_date, row.amount))
        elif row.stream_id is not None:
            by_stream.setdefault(row.stream_id, []).append((row.due_date, row.amount))
    return by_account, by_stream


def _card_payments(
    accounts: dict[str, Account],
    today: date,
    end: date,
    credits: dict[str, list[tuple[date, Decimal]]] | None = None,
    plans: dict[str, list[tuple[date, Decimal]]] | None = None,
) -> list[UpcomingPayment]:
    payments = []
    drift = plan_drift("MONTHLY")
    for account in accounts.values():
        liability = account.liability
        if liability is None or liability.next_payment_due_date is None:
            continue
        if account.payment_hidden:
            # A detected payment from checking stands for it instead.
            continue
        due = liability.next_payment_due_date
        # Plaid leaves the old due date in place until the next statement
        # closes. A past date that Plaid does not flag as overdue is therefore
        # almost always a cycle already paid, not a missed payment.
        settled = due < today and not liability.is_overdue
        since = liability.last_statement_issue_date or (due - _NO_STATEMENT_LOOKBACK)
        own_plans = (plans or {}).get(account.account_id, [])
        # Each payment goes at the amount chosen for it, else the usual one:
        # the last amount paid before this cycle, or the latest once it is
        # settled. Choosing one month's never changes another's.
        usual, usual_basis = _usual_payment(
            account, last_paid(account, credits, None if settled else since)
        )
        # Never more than is owed; the bank's minimum already is not.
        owed = max(account.current_balance or ZERO, ZERO)

        def plan_for(on: date) -> tuple[Decimal | None, str]:
            chosen = _chosen(own_plans, on, drift)
            amount, basis = (chosen, "planned") if chosen is not None else (usual, usual_basis)
            # A statement is capped further down: what was already paid of it
            # has left the balance too, and must not count twice.
            if amount is not None and basis not in ("minimum", "statement"):
                amount = min(amount, owed)
            return amount, basis

        common = dict(
            source="card",
            ref_id=account.account_id,
            name=account_label(account),
            editable=True,
            autopay=True if account.autopay_full or account.autopay_amount is not None else None,
            account=account.item.institution_name,
            **pay_from(account.pay_from_account_id, accounts),
        )
        still_due = ZERO
        if not settled and due <= end:
            target, basis = plan_for(due)
            # Whether it is paid comes from the synced transactions alone:
            # payments posted to the card since the statement was issued.
            # Some banks (Barclays, for one) report the last payment's amount
            # but never its date, so the card's own transactions are the
            # dependable signal; the bank's date is used where given, unless
            # a fixed figure says how much is coming.
            cycle = [
                (on, amt)
                for on, amt in (credits or {}).get(account.account_id, [])
                if on > since
            ]
            paid_amount = sum((amt for _, amt in cycle), ZERO) or None
            paid = bool(paid_amount and paid_amount >= (target or ZERO))
            if basis not in ("planned", "autopay", "statement"):
                paid = paid or bool(
                    liability.last_payment_date
                    and liability.last_statement_issue_date
                    and liability.last_payment_date >= liability.last_statement_issue_date
                )
            # Part of it already paid: only the rest is still due.
            amount = target
            if amount is not None and paid_amount and not paid:
                amount = amount - paid_amount
            if amount is not None and basis == "statement" and not paid:
                amount = min(amount, owed)
            still_due = ZERO if paid or amount is None else amount
            payments.append(
                UpcomingPayment(
                    **common,
                    due_date=due,
                    amount=amount,
                    amount_basis=basis,
                    statement_balance=liability.last_statement_balance,
                    overdue=bool(liability.is_overdue) and not paid,
                    paid=paid,
                    paid_amount=paid_amount,
                    paid_date=cycle[0][0] if cycle else None,
                )
            )
        # The months after this one are projected, each at its own chosen
        # amount or the usual one, until what is owed now is paid off. New
        # charges would add to that, but are not guessed at. A minimum moves
        # with the balance, but today's is far closer than leaving the payment
        # out, which made the money look spare.
        remaining = owed - still_due
        for on in occurrences(due, "monthly", end, due.day):
            if on <= due or on < today:
                continue
            if remaining <= 0:
                break
            amount, basis = plan_for(on)
            if basis == "statement":
                # All that is owed now is on the next statement.
                amount = remaining
            if amount is None or amount <= 0:
                continue
            amount = min(amount, remaining)
            payments.append(
                UpcomingPayment(
                    **common, due_date=on, amount=amount, amount_basis=basis, estimated=True
                )
            )
            remaining -= amount
    return payments


# How far apart the two sides of one payment can post: checking a day or two
# after the card, or before it.
_SAME_PAYMENT_WITHIN = 4


async def _paid_cards(
    session: AsyncSession, streams: list[RecurringStream], accounts: dict[str, Account]
) -> dict[str, str]:
    """Detected payments that are a linked card's or loan's own payments.

    A stream seen leaving a bank account is matched, transaction by
    transaction, against the payments the linked cards received: the same
    amount to the cent within a few days. Chase pays all its cards from one
    autopay, so the card that most of a stream's payments landed on wins,
    and it takes two matches, or every one there is, to count.

    Returns stream_id -> the card's account_id.
    """
    cards = [
        a.account_id
        for a in accounts.values()
        if a.type in _DEBT_TYPES and a.in_plan and a.liability is not None
    ]
    candidates = [
        s
        for s in streams
        if s.transaction_ids
        and not s.not_duplicate
        and getattr(accounts.get(s.account_id), "type", None) == "depository"
    ]
    if not cards or not candidates:
        return {}
    ids = [tid for s in candidates for tid in s.transaction_ids]
    paid_out = {
        tid: (on, Decimal(amount))
        for tid, on, amount in (
            await session.execute(
                select(Transaction.transaction_id, Transaction.date, Transaction.amount)
                .where(Transaction.transaction_id.in_(ids), Transaction.amount > 0)
            )
        ).all()
    }
    if not paid_out:
        return {}
    earliest = min(on for on, _ in paid_out.values()) - timedelta(days=_SAME_PAYMENT_WITHIN)
    received = (
        await session.execute(
            select(Transaction.account_id, Transaction.date, Transaction.amount).where(
                Transaction.account_id.in_(cards),
                Transaction.amount < 0,
                Transaction.date >= earliest,
            )
        )
    ).all()
    matches: dict[str, str] = {}
    for stream in candidates:
        own = [paid_out[t] for t in stream.transaction_ids if t in paid_out]
        tally: dict[str, int] = {}
        for on, amount in own:
            for card, landed, credit in received:
                if (
                    -Decimal(credit) == amount
                    and abs((landed - on).days) <= _SAME_PAYMENT_WITHIN
                ):
                    tally[card] = tally.get(card, 0) + 1
                    break
        if not tally:
            continue
        card, n = max(tally.items(), key=lambda kv: kv[1])
        if n >= 2 or n == len(own):
            matches[stream.stream_id] = card
    return matches


def _is_loan_payment(stream: RecurringStream) -> bool:
    # Mortgages, student and personal loans, and payments to cards that are
    # not linked: all filed under LOAN_PAYMENTS.
    return stream.category_primary == "LOAN_PAYMENTS" or (
        stream.category_detailed or ""
    ).startswith("LOAN_PAYMENTS")


# How early a payment can go out and still be the one Plaid predicted.
_PAID_EARLY_BY = timedelta(days=7)
_WORD = re.compile(r"[a-z]{4,}")
# Words in ACH descriptions that say nothing about who is being paid.
_NOISE = {"orig", "name", "entry", "descr", "payment", "pymt", "online", "transfer",
          "from", "with", "card", "ending", "autopay", "auto", "mortg", "loan", "trace"}


def _words(text: str | None) -> set[str]:
    return set(_WORD.findall((text or "").lower())) - _NOISE


async def _paid_streams(
    session: AsyncSession,
    streams: list[RecurringStream],
    today: date,
    everything: list[RecurringStream] | None = None,
) -> set[str]:
    """Detected payments whose next occurrence has already gone out.

    Plaid keeps predicting a payment until it has folded the transaction into
    the stream, which trails the money by days, and a pending ACH carries a
    different description from the posted one ("ORIG CO NAME:DOVENMUEHLE"
    rather than "DOVENMUEHLE MTG MORTG PYMT"). Left alone, a mortgage paid
    yesterday stays due today, and the planner moves money to cover it
    again. So a stream counts as paid when its account has an outflow, newer
    than the last one Plaid gave the stream, from up to a week before the
    predicted date: the same amount within 2%, or a name sharing a word with
    the stream's and within 25% of the amount (an escrow change). Each
    transaction pays one stream at most.

    A transaction that belongs to another stream never counts: one Plaid has
    already put there, or, going by amount alone, one that carries another
    stream's name. Two lenders can be paid much the same amount days apart.
    ``everything`` is every stream to check that against, hidden ones too.
    """
    due = {
        st.stream_id: st
        for st in streams
        if st.predicted_next_date is not None
        and today <= st.predicted_next_date <= today + _PAID_EARLY_BY
    }
    if not due:
        return set()
    earliest = min(st.predicted_next_date for st in due.values()) - _PAID_EARLY_BY
    txns = (
        await session.scalars(
            select(Transaction).where(
                Transaction.account_id.in_({st.account_id for st in due.values()}),
                Transaction.amount > 0,
                Transaction.date >= earliest,
            )
        )
    ).all()
    others = everything if everything is not None else streams
    owner = {tid: o.stream_id for o in others for tid in o.transaction_ids or []}
    names_of = {
        o.stream_id: _words(o.description) | _words(o.merchant_name) for o in others
    }
    used: set[str] = set()
    paid: set[str] = set()
    # Closest-to-predicted first, so two similar streams take the right one.
    for st in sorted(due.values(), key=lambda st: st.predicted_next_date):
        expected = st.last_amount or st.average_amount
        if expected is None or expected <= 0:
            continue
        known = set(st.transaction_ids or [])
        names = _words(st.description) | _words(st.merchant_name)
        for t in sorted(txns, key=lambda t: abs((t.date - st.predicted_next_date).days)):
            if (
                t.transaction_id in used
                or t.transaction_id in known
                or owner.get(t.transaction_id, st.stream_id) != st.stream_id
                or t.account_id != st.account_id
                or t.date < st.predicted_next_date - _PAID_EARLY_BY
                or (st.last_date is not None and t.date <= st.last_date)
            ):
                continue
            off = abs(t.amount - expected) / expected
            words = _words(t.name) | _words(t.merchant_name)
            named = bool(names & words)
            elsewhere = not named and any(
                words & theirs for sid, theirs in names_of.items() if sid != st.stream_id
            )
            if (off <= Decimal("0.02") and not elsewhere) or (
                named and off <= Decimal("0.25")
            ):
                used.add(t.transaction_id)
                paid.add(st.stream_id)
                break
    return paid


def _stream_payments(
    streams: list[RecurringStream],
    accounts: dict[str, Account],
    today: date,
    end: date,
    plans: dict[str, list[tuple[date, Decimal]]] | None = None,
    paid: set[str] | None = None,
) -> list[UpcomingPayment]:
    payments = []
    for stream in streams:
        if stream.predicted_next_date is None:
            continue
        already_paid = stream.stream_id in (paid or set())
        usual, usual_basis = stream_amount(stream)
        own_plans = (plans or {}).get(stream.stream_id, [])
        drift = plan_drift(stream.frequency)
        frequency = PLAID_FREQUENCIES.get(stream.frequency or "")
        if stream.frequency == "SEMI_MONTHLY":
            frequency = "semi_monthly"
        # UNKNOWN frequency: trust the one predicted date and nothing beyond.
        for due in occurrences(stream.predicted_next_date, frequency or "once", end):
            # A prediction already in the past is stale, not overdue — the
            # stream is detected, not owed.
            if due < today:
                continue
            if already_paid:
                # This one went out early or is still pending: the balance
                # already reflects it. Later ones are still to come.
                already_paid = False
                continue
            chosen = _chosen(own_plans, due, drift)
            payments.append(
                UpcomingPayment(
                    source="recurring",
                    ref_id=stream.stream_id,
                    name=clean_name(stream.merchant_name or stream.description or "Recurring"),
                    due_date=due,
                    amount=chosen if chosen is not None else usual,
                    amount_basis="planned" if chosen is not None else usual_basis,
                    # A loan payment Plaid sees only from the paying side —
                    # a mortgage, a student loan — is planned like a card's.
                    editable=_is_loan_payment(stream),
                    account=(
                        account_label(accounts[stream.account_id])
                        if stream.account_id in accounts
                        else None
                    ),
                    estimated=True,
                    # Plaid saw it leave this account, so that is what pays it.
                    **pay_from(stream.account_id, accounts),
                )
            )
    return payments


async def build_upcoming(
    session: AsyncSession, today: date, days: int
) -> UpcomingResponse:
    end = today + timedelta(days=days)

    bills = list(
        (
            await session.scalars(
                select(Bill).where(Bill.active.is_(True), Bill.next_due_date <= end)
            )
        ).all()
    )
    accounts = list(
        (
            await session.scalars(
                select(Account).options(
                    selectinload(Account.liability), selectinload(Account.item)
                )
            )
        ).all()
    )
    # Loan payments and outbound transfers stay in. Filtering them by category
    # looked like it would avoid double-counting linked cards, but on real data
    # it dropped the mortgage, student loans and cards at unlinked lenders —
    # the payments Plaid can only see from the checking side. Where a stream
    # does duplicate a linked liability, the user hides it.
    all_streams = list(
        (
            await session.scalars(
                select(RecurringStream).where(
                    RecurringStream.direction == "outflow",
                    RecurringStream.is_active.is_(True),
                )
            )
        ).all()
    )
    streams = [s for s in all_streams if not s.hidden]
    by_id = {a.account_id: a for a in accounts}
    credits = await _card_credits(session, by_id, today)
    card_plans, stream_plans = await _plans(session, today)

    # Accounts left out of the plan: nothing they pay, and no card of theirs,
    # belongs on this timeline.
    excluded = {a.account_id for a in accounts if not a.in_plan}
    payments = (
        _bill_payments(bills, by_id, today, end)
        + _card_payments(by_id, today, end, credits, card_plans)
        + _stream_payments(
            streams, by_id, today, end, stream_plans,
            await _paid_streams(session, streams, today, all_streams),
        )
    )
    payments = [
        p
        for p in payments
        if p.pay_from_account_id not in excluded
        and not (p.source == "card" and p.ref_id in excluded)
    ]

    # A detected payment that is a linked card's own payment, seen from
    # checking, counts it twice. Flag both rows so the user keeps one; once
    # the card's own row is hidden, the stream is what pays the card down.
    paid_cards = await _paid_cards(session, streams, by_id)
    card_rows = {p.ref_id: p for p in payments if p.source == "card"}
    for p in payments:
        card_id = paid_cards.get(p.ref_id) if p.source == "recurring" else None
        if card_id is None or card_id in excluded:
            continue
        card = by_id[card_id]
        if card.payment_hidden:
            p.pays_account_id = card_id
            continue
        p.duplicate_source, p.duplicate_ref_id, p.duplicate_name = (
            "card", card_id, account_label(card)
        )
        row = card_rows.get(card_id)
        if row is not None and row.duplicate_ref_id is None:
            row.duplicate_source, row.duplicate_ref_id, row.duplicate_name = (
                "recurring", p.ref_id, p.name
            )
    payments.sort(key=lambda p: (p.due_date, p.name.lower()))

    # Card-charged payments are already inside that card's own payment.
    total_due = sum(
        (
            p.amount
            for p in payments
            if p.amount is not None and not p.paid and p.pay_from == "cash"
        ),
        ZERO,
    )
    return UpcomingResponse(start=today, end=end, payments=payments, total_due=total_due)


def _payments_left(today: date, ends: date, next_due: date | None) -> int:
    """Monthly payments due from today up to the promo's end, at least one.

    Counted on the real due dates where known: a promo ending Sep 30 with
    payments due on the 1st has one fewer than the months between suggest.
    """
    if next_due is None:
        return max(1, math.ceil((ends - today).days / 30.4375))
    first = next_on_or_after(next_due, "monthly", today, next_due.day)
    return max(1, sum(1 for _ in occurrences(first, "monthly", ends, next_due.day)))


def _rates(
    debt: DebtOut,
    base_apr: Decimal | None,
    promo_apr: Decimal | None,
    promo_ends_on: date | None,
    promo_balance: Decimal | None,
    deferred: bool,
    today: date,
    planned: Decimal | None = None,
) -> DebtOut:
    """Fill in the rate fields, working out what a promo means today.

    ``planned`` is what will be paid each month: a fixed autopay, else the
    last amount paid, never less than the minimum.
    """
    active = (
        promo_apr is not None and promo_ends_on is not None and promo_ends_on >= today
    )
    update: dict = {
        "base_apr": base_apr,
        "apr": base_apr,
        "promo_apr": promo_apr,
        "promo_ends_on": promo_ends_on,
        "promo_balance": promo_balance,
        "promo_deferred_interest": deferred,
        "promo_active": active,
    }
    if active and debt.balance > 0:
        covered = min(promo_balance, debt.balance) if promo_balance is not None else debt.balance
        # Payments above the minimum go to the highest-rate part of a balance
        # first, so while any of it is outside the promo, that part is what
        # an extra dollar pays down.
        if covered >= debt.balance:
            update["apr"] = promo_apr
        left = _payments_left(today, promo_ends_on, debt.next_due_date)
        needed = (covered / left).quantize(CENT, rounding=ROUND_UP)
        update["promo_monthly_needed"] = needed
        update["promo_payments_left"] = left
        if planned is not None:
            update["promo_on_track"] = planned >= needed
            update["promo_left_at_end"] = max(covered - planned * left, ZERO)
    return debt.model_copy(update=update)


def _target(debts: list[DebtOut]) -> tuple[DebtOut | None, str | None]:
    """Where extra money should go now.

    A deferred-interest promo the minimum will not clear in time comes first,
    soonest end date first: missing it charges back every month of waived
    interest at once. Otherwise the highest current rate, the smaller balance
    on a tie since it clears sooner. A 0% promo sits low until it ends, then
    ranks by its regular rate from that day.
    """
    owing = [d for d in debts if d.balance > 0]
    at_risk = [
        d
        for d in owing
        if d.promo_active and d.promo_deferred_interest and d.promo_on_track is not True
    ]
    if at_risk:
        d = min(at_risk, key=lambda d: d.promo_ends_on)
        return d, (
            f"Deferred-interest promo ends {d.promo_ends_on:%b %-d, %Y}: "
            f"${d.promo_monthly_needed:,.2f}/mo clears it in time"
            + ("" if d.minimum_payment is None else f", the ${d.minimum_payment:,.2f} minimum does not")
            + "."
        )
    rated = [d for d in owing if d.apr is not None and d.apr > 0]
    if not rated:
        return None, None
    d = max(rated, key=lambda d: (d.apr, -d.balance))
    reason = f"Highest rate right now, {d.apr:.2f}% APR."
    if d.promo_active and d.apr != d.promo_apr:
        reason += (
            f" Part of it is on a {d.promo_apr:.2f}% promo; extra payments go to"
            " the rest first."
        )
    return d, reason


# A holding's category for a detected loan payment's, and the debt list's kind
# for a holding's category.
_HOLDING_FOR = {
    "MORTGAGE": "mortgage",
    "CAR": "auto_loan",
    "STUDENT_LOAN": "student_loan",
    "PERSONAL_LOAN": "personal_loan",
}
_KIND_FOR = {"mortgage": "mortgage", "student_loan": "student"}


def _guess_holding(stream: RecurringStream) -> str:
    detailed = stream.category_detailed or ""
    if "mortgage" in f"{stream.description} {stream.merchant_name}".lower():
        return "mortgage"
    return next(
        (h for k, h in _HOLDING_FOR.items() if detailed == f"LOAN_PAYMENTS_{k}_PAYMENT"), "other"
    )


async def _debt_streams(session: AsyncSession) -> list[RecurringStream]:
    """Detected payments leaving the user's own bank accounts, hidden ones left out."""
    return list(
        (
            await session.scalars(
                select(RecurringStream)
                .join(Account, Account.account_id == RecurringStream.account_id)
                .where(
                    RecurringStream.direction == "outflow",
                    RecurringStream.is_active.is_(True),
                    RecurringStream.hidden.is_(False),
                    Account.type == "depository",
                    Account.in_plan.is_(True),
                )
                .order_by(RecurringStream.stream_id)
            )
        ).all()
    )


async def _pay_streams(
    session: AsyncSession, streams: list[RecurringStream], accounts: list[Account], today: date
) -> dict[str, RecurringStream]:
    """The detected payment of each linked loan the bank reports none for: one
    leaving the bank with the lender's name on it."""
    credits = await _card_credits(session, {a.account_id: a for a in accounts}, today)
    left = sorted(streams, key=lambda s: not _is_loan_payment(s))
    found: dict[str, RecurringStream] = {}
    for a in sorted(accounts, key=lambda a: -(a.current_balance or ZERO)):
        if a.type != "loan" or _usual_payment(a, last_paid(a, credits))[0] is not None:
            continue
        names = _words(a.name) | _words(a.nickname) | _words(a.item.institution_name)
        match = next(
            (
                s
                for s in left
                if s.predicted_next_date
                and names & (_words(s.description) | _words(s.merchant_name))
            ),
            None,
        )
        if match is not None:
            left.remove(match)
            found[a.account_id] = match
    return found


async def build_debts(session: AsyncSession, today: date) -> DebtsResponse:
    """Everything owed, wherever it is known from: linked cards and loans, bills
    with a balance, and what was entered by hand under what is owed. A loan
    only seen being paid is listed apart, since its balance is not known."""
    debts: list[DebtOut] = []
    streams = await _debt_streams(session)
    holdings = (
        await session.scalars(select(Holding).where(Holding.kind == "debt").order_by(Holding.id))
    ).all()
    claimed = {h.stream_id for h in holdings if h.stream_id}

    rows = (
        await session.execute(
            select(Account, Item.institution_name)
            .join(Item, Account.item_id == Item.item_id)
            .options(selectinload(Account.liability), selectinload(Account.item))
            .where(Account.type.in_(_DEBT_TYPES), Account.in_plan.is_(True))
        )
    ).all()
    pays = await _pay_streams(
        session,
        [s for s in streams if s.stream_id not in claimed],
        [a for a, _ in rows if a.current_balance is not None],
        today,
    )
    for account, institution in rows:
        # For credit and loan accounts Plaid's current balance is what is owed.
        if account.current_balance is None:
            continue
        liability = account.liability
        plaid_apr = (
            (liability.purchase_apr or liability.interest_rate_percentage)
            if liability
            else None
        )
        debt = DebtOut(
            source="plaid",
            ref_id=account.account_id,
            name=account_label(account),
            institution=institution,
            kind=liability.liability_type if liability else account.type,
            balance=account.current_balance,
            credit_limit=account.credit_limit,
            apr_overridden=account.apr_override is not None,
            plaid_aprs=(liability.aprs or []) if liability else [],
            minimum_payment=liability.minimum_payment_amount if liability else None,
            next_due_date=liability.next_payment_due_date if liability else None,
            statement_balance=(
                liability.last_statement_balance if liability else None
            ),
            is_overdue=bool(liability and liability.is_overdue),
            autopay_amount=account.autopay_amount,
            autopay_full=account.autopay_full,
            stream_id=pays[account.account_id].stream_id if account.account_id in pays else None,
        )
        debts.append(
            _rates(
                debt,
                account.apr_override if account.apr_override is not None else plaid_apr,
                account.promo_apr,
                account.promo_ends_on,
                account.promo_balance,
                account.promo_deferred_interest,
                today,
                planned_payment(account),
            )
        )

    bills = (
        await session.scalars(
            select(Bill).where(Bill.active.is_(True), Bill.balance.is_not(None))
        )
    ).all()
    for bill in bills:
        debt = DebtOut(
            source="manual",
            ref_id=str(bill.id),
            name=bill.name,
            kind="loan",
            balance=bill.balance,
            minimum_payment=bill.amount,
            next_due_date=effective_due(bill, today),
            is_overdue=not bill.autopay and bill.next_due_date < today,
        )
        debts.append(
            _rates(
                debt,
                bill.apr,
                bill.promo_apr,
                bill.promo_ends_on,
                bill.promo_balance,
                bill.promo_deferred_interest,
                today,
                bill.amount,
            )
        )

    by_stream = {s.stream_id: s for s in streams}
    for h in holdings:
        stream = by_stream.get(h.stream_id or "")
        payment = stream_amount(stream)[0] if stream else None
        debt = DebtOut(
            source="holding",
            ref_id=f"holding:{h.id}",
            name=h.name,
            kind=_KIND_FOR.get(h.category, "loan"),
            balance=h.value,
            minimum_payment=payment,
            next_due_date=stream.predicted_next_date if stream else None,
            stream_id=stream.stream_id if stream else None,
            holding=HoldingOut.model_validate(h),
        )
        debts.append(_rates(debt, h.apr, None, None, None, False, today, payment))

    # A payment to a linked card is that card's; one filed as a card payment
    # that matches none may still be, so those are not asked about.
    linked = {a.account_id: a for a, _ in rows}
    loans = [
        s
        for s in streams
        if s.stream_id not in claimed
        and s.stream_id not in {p.stream_id for p in pays.values()}
        and (_is_loan_payment(s) or s.commitment == "debt")
        and not (s.category_detailed or "").endswith("CREDIT_CARD_PAYMENT")
    ]
    to_linked = await _paid_cards(session, loans, linked)
    unknown = [
        UnknownDebt(
            stream_id=s.stream_id,
            name=clean_name(s.merchant_name or s.description or "Loan"),
            payment=stream_amount(s)[0],
            next_due_date=s.predicted_next_date,
            category=_guess_holding(s),
        )
        for s in loans
        if s.stream_id not in to_linked
    ]

    # Highest current rate first; unknown rates last, biggest balance first
    # within a rate.
    debts.sort(key=lambda d: (d.apr is None, -(d.apr or 0), -d.balance))
    target, reason = _target(debts)
    return DebtsResponse(
        debts=debts,
        unknown=unknown,
        total_balance=sum((d.balance for d in debts), ZERO),
        total_minimum=sum(
            (d.minimum_payment for d in debts if d.minimum_payment is not None), ZERO
        ),
        target=target,
        target_reason=reason,
    )
