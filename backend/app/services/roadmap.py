"""Where every balance goes, month by month, if the plan is followed.

Each card and loan is walked forward from what is owed now: interest at its
own rate, the recurring charges known to land on it, less what it is planned
to be paid (the same amount the Upcoming table uses). A promo rate holds until
its end date and the regular one applies from then. Savings is what has been
set aside plus the set amount each payday, as in services.ledger; money only
passing through on its way to a bill is left out, or every month end would
show the mortgage payment as savings.

Following the plan also means that extra money, and the payment a cleared debt
no longer needs, goes to the debt services.bills would name as the target that
month. Mortgages are left out, as are loans whose balance is not known: those
are listed, so a total is not mistaken for everything owed.

Everyday card spending is not guessed at, so this is the best case. What a
typical recent month put on each card, and paid off it, is reported beside it
for the what-ifs: ``payments`` and ``charges`` replace a debt's monthly payment
and what lands on it from next month on. The same walk without any what-if is
returned too, to compare with.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from statistics import median

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models import Account, Bill, RecurringStream, Transaction
from ..schemas import (
    LedgerEntry,
    MissingDebt,
    RoadmapDebt,
    RoadmapMonth,
    RoadmapResponse,
    RoadmapSavings,
)
from .bills import (
    CENT,
    ZERO,
    _card_credits,
    _chosen,
    _is_loan_payment,
    _plans,
    _usual_payment,
    _words,
    build_debts,
    build_upcoming,
    clean_name,
    is_card_payment,
    last_paid,
    plan_drift,
    stream_amount,
)
from .ledger import build_ledger
from .sankey import effective, own_flows
from .schedule import PLAID_FREQUENCIES, add_months, occurrences

# Interest a card charges is worked out here, so the detected stream of past
# interest charges must not be added on top.
_INTEREST = re.compile(r"interest charge", re.I)


@dataclass
class Debt:
    ref_id: str
    balance: Decimal
    rate: Decimal | None = None
    promo_rate: Decimal | None = None
    promo_ends: date | None = None
    # How much of the balance the promo covers; None for all of it.
    promo_balance: Decimal | None = None
    deferred: bool = False
    # Planned payment and known charges, by index of the month they fall in.
    payments: list[Decimal] = field(default_factory=list)
    charges: list[Decimal] = field(default_factory=list)
    # The part of each month's planned payment due before the promo ends.
    in_promo: list[Decimal] = field(default_factory=list)
    # Autopay pays the whole statement: from next month on all of it is paid
    # and none of it is charged interest.
    full: bool = False


@dataclass
class Walk:
    balances: dict[str, list[Decimal]]
    interest: dict[str, Decimal]


def month_ends(today: date, months: int) -> list[date]:
    """The end of this month and of each of the ``months`` after it."""
    first = today.replace(day=1)
    out = []
    for i in range(months + 1):
        d = add_months(first, i)
        out.append(d.replace(day=calendar.monthrange(d.year, d.month)[1]))
    return out


def project(
    debts: list[Debt],
    today: date,
    ends: list[date],
    extra: Decimal = ZERO,
    once: Decimal = ZERO,
    roll: bool = True,
) -> Walk:
    """Each debt's balance now and at each of ``ends``.

    ``once`` is sent in the month under way, ``extra`` in every later one.
    With ``roll``, what a cleared debt no longer needs goes to the next.
    """
    promo: dict[str, Decimal] = {}
    regular: dict[str, Decimal] = {}
    waived: dict[str, Decimal] = {}
    for d in debts:
        live = d.promo_rate is not None and d.promo_ends is not None and d.promo_ends >= today
        covered = d.balance if d.promo_balance is None else min(d.promo_balance, d.balance)
        promo[d.ref_id] = max(covered, ZERO) if live else ZERO
        regular[d.ref_id] = d.balance - promo[d.ref_id]
        waived[d.ref_id] = ZERO
    balances = {d.ref_id: [d.balance] for d in debts}
    charged = {d.ref_id: ZERO for d in debts}

    def owed(d: Debt) -> Decimal:
        return promo[d.ref_id] + regular[d.ref_id]

    def pay(d: Debt, amount: Decimal) -> Decimal:
        """Pay what is owed up to ``amount``, dearest part first."""
        paid = ZERO
        for part in (regular, promo):
            take = min(max(part[d.ref_id], ZERO), amount - paid)
            part[d.ref_id] -= take
            paid += take
        return paid

    start = today
    for i, end in enumerate(ends):
        # The month under way is part gone; every later one is a twelfth.
        share = Decimal((end - today).days) / 365 if i == 0 else Decimal(1) / 12
        spare = once if i == 0 else extra
        for d in debts:
            k = d.ref_id
            rate = ZERO if d.full else (d.rate or ZERO) / 100
            if promo[k] > 0 and d.promo_ends < start:
                # Ended before this month: the rest is at the regular rate,
                # with the waived interest charged back if it was deferred.
                back = waived[k].quantize(CENT) if d.deferred else ZERO
                regular[k] += promo[k] + back
                charged[k] += back
                promo[k] = ZERO
            waived[k] += promo[k] * rate * share
            interest = (
                max(regular[k], ZERO) * rate * share
                + promo[k] * (d.promo_rate or ZERO) / 100 * share
            ).quantize(CENT)
            charged[k] += interest
            regular[k] += interest + (d.charges[i] if i < len(d.charges) else ZERO)
        for d in debts:
            if d.full and i:
                # Only what was spent, so there is no payment to free up.
                pay(d, owed(d))
                continue
            planned = d.payments[i] if i < len(d.payments) else ZERO
            left = planned - pay(d, planned)
            if roll:
                spare += left

        def rank(d: Debt):
            # As services.bills._target: a deferred promo about to charge
            # interest back first, then the highest rate, smaller on a tie.
            k = d.ref_id
            if promo[k] > 0 and d.deferred:
                if sum(d.in_promo[i + 1:], ZERO) < promo[k]:
                    return (0, d.promo_ends.toordinal(), ZERO)
            rate = d.rate if regular[k] > 0 else d.promo_rate
            return (1, -(rate or ZERO), owed(d))

        while spare > 0:
            owing = [d for d in debts if owed(d) > 0]
            if not owing:
                break
            spare -= pay(min(owing, key=rank), spare)
        for d in debts:
            balances[d.ref_id].append(owed(d))
        start = end + timedelta(days=1)
    return Walk(balances=balances, interest=charged)


def cleared(line: list[Decimal]) -> int | None:
    """When a balance reaches zero to stay, as an index into ``line``."""
    if line[-1] > 0:
        return None
    return max((i + 1 for i, b in enumerate(line) if b > 0), default=0)


async def _typical_months(
    session: AsyncSession, cards: list[str], today: date
) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    """What a typical month puts on each card, and pays off it.

    The middle of the last three full months, so one trip or one balance
    transfer does not set it. Only cards with purchases or payments seen.
    """
    first = today.replace(day=1)
    since = add_months(first, -3)
    rows = (
        await session.execute(
            select(
                Transaction.account_id,
                Transaction.date,
                Transaction.amount,
                Transaction.category_primary,
                Transaction.pfc_primary,
                Transaction.name,
            ).where(
                Transaction.account_id.in_(cards),
                Transaction.date >= since,
                Transaction.date < first,
                Transaction.pending.is_(False),
            )
        )
    ).all()
    spent: dict[str, list[Decimal]] = {}
    paid: dict[str, list[Decimal]] = {}
    for account_id, on, amount, category, pfc, name in rows:
        month = (on.year - since.year) * 12 + on.month - since.month
        kinds = {category, pfc}
        if amount > 0:
            # Interest is worked out in the walk; a balance moved onto the
            # card is not spending.
            if kinds & {"BANK_FEES", "TRANSFER_OUT"}:
                continue
            spent.setdefault(account_id, [ZERO] * 3)[month] += Decimal(amount)
        elif is_card_payment(category, pfc, name):
            paid.setdefault(account_id, [ZERO] * 3)[month] -= Decimal(amount)
    return (
        {k: median(v) for k, v in spent.items()},
        {k: median(v) for k, v in paid.items()},
    )


def _is_mortgage(stream: RecurringStream) -> bool:
    return "MORTGAGE" in (stream.category_detailed or "") or "mortgage" in (
        f"{stream.description} {stream.merchant_name}".lower()
    )


def _due_in(ends: list[date], first: date, frequency: str) -> list[list[date]]:
    """The dates ``first`` repeats on, grouped by month."""
    out: list[list[date]] = [[] for _ in ends]
    index = {(e.year, e.month): i for i, e in enumerate(ends)}
    for on in occurrences(first, frequency, ends[-1], first.day):
        i = index.get((on.year, on.month))
        if i is not None:
            out[i].append(on)
    return out


# How far apart the two sides of a recurring move between accounts can be.
_SAME_MOVE = timedelta(days=4)
# Categories the plan already counts as a debt or a bill.
_PLANNED = {"LOAN_PAYMENTS", "RENT_AND_UTILITIES"}


def split_month(
    entries: list[LedgerEntry],
    debt_keys: set[str],
    debt_streams: set[str],
    first: date,
    last: date,
    months: int,
    everyday: Decimal = ZERO,
) -> RoadmapMonth | None:
    """Average income a month between two dates, and what it goes on."""
    income = bills = debt = savings = ZERO
    within = [e for e in entries if first <= e.date <= last and e.amount is not None]
    if not any(e.kind == "paycheck" for e in within):
        return None
    out = [
        e for e in within
        if e.kind == "payment" and e.payment.pay_from == "cash" and not e.payment.paid
    ]
    for e in within:
        if e.kind == "transfer":
            # Money moved between the user's own accounts is on both sides.
            same = next(
                (o for o in out if o.amount == e.amount and abs(o.date - e.date) <= _SAME_MOVE
                 and o.from_key != e.to_key and o.to_key is None),
                None,
            )
            if same is not None:
                out.remove(same)
            else:
                income += e.amount
        elif e.kind == "paycheck":
            income += e.amount
        elif e.kind == "save":
            savings += e.amount
            if e.from_key is None:
                income += e.amount  # sent by payroll, so not in the paycheck
    for e in out:
        if e.to_key in debt_keys or e.payment.ref_id in debt_streams:
            debt += e.amount
        else:
            bills += e.amount

    def each(x: Decimal) -> Decimal:
        return (x / months).quantize(CENT)
    parts = [each(x) for x in (income, bills, debt, savings)]
    return RoadmapMonth(
        income=parts[0], bills=parts[1], debt=parts[2], savings=parts[3], everyday=everyday,
        left=parts[0] - parts[1] - parts[2] - parts[3] - everyday,
    )


async def _everyday(
    session: AsyncSession, accounts: list[Account], bills: list[Bill], today: date
) -> Decimal:
    """What a typical month spends straight from bank accounts on things the
    plan does not list: groceries by debit card, cash, Venmo."""
    first = today.replace(day=1)
    since = add_months(first, -3)
    txns = (
        await session.scalars(
            select(Transaction)
            .where(Transaction.date >= since - 2 * _SAME_MOVE, Transaction.date < first + 2 * _SAME_MOVE)
            .options(selectinload(Transaction.override))
        )
    ).all()
    listed: set[str] = set()
    for ids in (
        await session.scalars(
            select(RecurringStream.transaction_ids).where(RecurringStream.direction == "outflow")
        )
    ).all():
        listed.update(ids or [])
    banks = {a.account_id for a in accounts if a.type == "depository"}
    billed = [(b.amount, _words(b.name)) for b in bills]
    spent = [ZERO] * 3
    for t in own_flows(list(txns), accounts)[0]:
        if (
            t.amount <= 0
            or t.pending
            or t.account_id not in banks
            or t.transaction_id in listed
            or not since <= t.date < first
            or effective(t)[0] in _PLANNED
            # A local shop can share a word with the city's bill, but not the amount too.
            or any(
                t.amount == amount and words & (_words(t.name) | _words(t.merchant_name))
                for amount, words in billed
            )
        ):
            continue
        spent[(t.date.year - since.year) * 12 + t.date.month - since.month] += t.amount
    return median(spent)


async def build_roadmap(
    session: AsyncSession,
    today: date,
    months: int,
    extra: Decimal = ZERO,
    once: Decimal = ZERO,
    roll: bool = True,
    payments_to: dict[str, Decimal] | None = None,
    charges_to: dict[str, Decimal] | None = None,
) -> RoadmapResponse:
    ends = month_ends(today, months)
    index = {(e.year, e.month): i for i, e in enumerate(ends)}
    listed = [
        d for d in (await build_debts(session, today)).debts
        if d.kind != "mortgage" and d.balance > 0
    ]
    accounts = {
        a.account_id: a
        for a in (
            await session.scalars(
                select(Account).options(
                    selectinload(Account.liability), selectinload(Account.item)
                )
            )
        ).all()
    }
    bills = {str(b.id): b for b in (await session.scalars(select(Bill))).all()}
    streams = [
        s
        for s in (
            await session.scalars(
                select(RecurringStream).where(
                    RecurringStream.direction == "outflow",
                    RecurringStream.is_active.is_(True),
                    RecurringStream.hidden.is_(False),
                )
            )
        ).all()
        if getattr(accounts.get(s.account_id), "type", None) == "depository"
        and accounts[s.account_id].in_plan
    ]
    card_plans, stream_plans = await _plans(session, today)
    credits = await _card_credits(session, accounts, today)
    ledger = await build_ledger(session, today, (ends[-1] - today).days)
    # What is still to be paid this month, already-paid cycles left out.
    now = (await build_upcoming(session, today, (ends[0] - today).days)).payments

    charges: dict[str, list[Decimal]] = {}
    saved: dict[str, list[Decimal]] = {}
    for e in ledger.entries:
        i = index.get((e.date.year, e.date.month))
        if e.amount is None or i is None:
            continue
        if e.kind == "save":
            saved.setdefault(e.to_key, [ZERO] * len(ends))[i] += e.amount
        elif (
            e.payment
            and e.payment.pay_from == "card"
            and not e.payment.paid
            and e.from_key
            and not _INTEREST.search(e.name)
        ):
            charges.setdefault(e.from_key, [ZERO] * len(ends))[i] += e.amount

    used: set[str] = set()
    debts: list[Debt] = []
    usual_of: dict[str, Decimal | None] = {}
    for d in listed:
        account = accounts.get(d.ref_id) if d.source == "plaid" else None
        bill = bills.get(d.ref_id) if d.source == "manual" else None
        if account:
            usual = _usual_payment(account, last_paid(account, credits))[0]
        else:
            usual = bill.amount if bill else None
        plans, drift, payer = card_plans.get(d.ref_id, []), plan_drift("MONTHLY"), d.ref_id
        first, frequency = d.next_due_date, bill.frequency if bill else "monthly"
        if usual is None and account is not None and account.type == "loan":
            # The bank reports no payment for it, but one is seen leaving
            # checking with the lender's name on it.
            names = _words(account.name) | _words(account.nickname)
            if account.item:
                names |= _words(account.item.institution_name)
            match = next(
                (
                    s
                    for s in sorted(streams, key=lambda s: not _is_loan_payment(s))
                    if s.stream_id not in used
                    and s.predicted_next_date
                    and names & (_words(s.description) | _words(s.merchant_name))
                ),
                None,
            )
            if match is not None:
                used.add(match.stream_id)
                usual = stream_amount(match)[0]
                payer, first = match.stream_id, match.predicted_next_date
                plans, drift = stream_plans.get(payer, []), plan_drift(match.frequency)
                frequency = PLAID_FREQUENCIES.get(match.frequency or "", "monthly")
        usual_of[d.ref_id] = usual
        due = _due_in(ends, first or today, frequency)

        def planned(ons: list[date]) -> Decimal:
            chosen = (_chosen(plans, on, drift) for on in ons)
            return sum((c if c is not None else usual or ZERO for c in chosen), ZERO)

        payments = [planned(ons) for ons in due]
        in_promo = [
            planned([on for on in ons if d.promo_ends_on and on <= d.promo_ends_on])
            for ons in due
        ]
        payments[0] = sum(
            (
                p.amount
                for p in now
                if not p.paid
                and p.amount is not None
                and p.due_date <= ends[0]
                and (p.ref_id == payer or p.pays_account_id == d.ref_id)
            ),
            ZERO,
        )
        debts.append(
            Debt(
                ref_id=d.ref_id,
                balance=d.balance,
                rate=d.base_apr,
                promo_rate=d.promo_apr,
                promo_ends=d.promo_ends_on,
                promo_balance=d.promo_balance,
                deferred=d.promo_deferred_interest,
                payments=payments,
                charges=charges.get(d.ref_id, []),
                in_promo=in_promo,
                full=bool(account and account.autopay_full),
            )
        )
    plan = project(debts, today, ends, roll=roll)

    # The what-ifs, from next month on: this month's payment is already set.
    def instead(line: list[Decimal], monthly: Decimal | None) -> list[Decimal]:
        if monthly is None:
            return line
        return [line[0] if line else ZERO, *[monthly] * (len(ends) - 1)]

    changed = [
        replace(
            d,
            payments=instead(d.payments, (payments_to or {}).get(d.ref_id)),
            charges=instead(d.charges, (charges_to or {}).get(d.ref_id)),
            full=d.full and d.ref_id not in (payments_to or {}),
            in_promo=(
                d.in_promo
                if (to := (payments_to or {}).get(d.ref_id)) is None
                else [ZERO if not p else to if i else p for i, p in enumerate(d.in_promo)]
            ),
        )
        for d in debts
    ]
    walk = project(changed, today, ends, extra, once, roll)
    spent, paid = await _typical_months(
        session, [d.ref_id for d in listed if d.kind == "credit"], today
    )

    def when(line: list[Decimal]) -> date | None:
        i = cleared(line)
        return None if i is None else [today, *ends][i]

    out = []
    for d in listed:
        known = charges.get(d.ref_id, [])
        monthly = (sum(known[1:], ZERO) / (len(ends) - 1)).quantize(CENT) if known else ZERO
        out.append(
            RoadmapDebt(
                ref_id=d.ref_id,
                name=d.name,
                group="cards" if d.kind == "credit" else "loans",
                rate=d.apr,
                base_rate=d.base_apr,
                promo_ends_on=d.promo_ends_on if d.promo_active else None,
                payment=monthly if d.autopay_full else usual_of[d.ref_id],
                pays_in_full=d.autopay_full,
                monthly_charges=monthly,
                typical_payment=paid.get(d.ref_id),
                typical_charges=spent.get(d.ref_id),
                balances=walk.balances[d.ref_id],
                interest=walk.interest[d.ref_id],
                clear_on=when(walk.balances[d.ref_id]),
                plan_clear_on=when(plan.balances[d.ref_id]),
            )
        )

    savings = []
    for book in ledger.accounts:
        account = accounts.get(book.key)
        if book.kind != "cash" or account is None:
            continue
        aside = book.reserved > 0 or book.save_per_paycheck
        running = book.reserved if aside else book.start_balance
        line = [running]
        for amount in saved.get(book.key, [ZERO] * len(ends)):
            running += amount
            line.append(running)
        savings.append(
            RoadmapSavings(ref_id=book.key, name=book.name, set_aside=bool(aside), balances=line)
        )

    missing = [
        MissingDebt(
            name=clean_name(s.merchant_name or s.description or "Loan"),
            payment=stream_amount(s)[0],
        )
        for s in streams
        if s.stream_id not in used
        and (_is_loan_payment(s) or s.commitment == "debt")
        and not (s.category_detailed or "").endswith("CREDIT_CARD_PAYMENT")
        and not _is_mortgage(s)
    ]

    year = min(months, 12)
    month = split_month(
        ledger.entries,
        {b.key for b in ledger.accounts if b.kind == "debt"},
        {s.stream_id for s in streams if _is_loan_payment(s) or s.commitment == "debt"},
        ends[0] + timedelta(days=1),
        ends[year],
        year,
        await _everyday(session, list(accounts.values()), list(bills.values()), today),
    )

    def total(group: str) -> list[Decimal]:
        lines = [plan.balances[d.ref_id] for d in out if d.group == group]
        return [sum(col, ZERO) for col in zip(*lines)] if lines else [ZERO] * (len(ends) + 1)

    return RoadmapResponse(
        dates=[today, *ends],
        debts=out,
        savings=savings,
        interest=sum(walk.interest.values(), ZERO),
        plan_cards=total("cards"),
        plan_loans=total("loans"),
        plan_interest=sum(plan.interest.values(), ZERO),
        missing=missing,
        month=month,
    )
