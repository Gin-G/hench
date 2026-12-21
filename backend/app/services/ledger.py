"""A running balance for every account across the upcoming timeline.

Each payment, paycheck and transfer in is posted in date order to the
accounts it touches, so every row carries the balance of each of them
straight before and straight after it:

* a payment leaves the bank account it is drawn from (or is charged to a
  card, raising what is owed on it);
* a card or loan payment, or a bill carrying a balance, also pays that debt
  down;
* a paycheck or transfer in lands in the bank account it is paid into.

Checking accounts are pooled as one, as in the planner; every other bank
account, card and loan keeps its own balance.

A bill drawn from savings (say) is assumed funded from checking: whatever
savings cannot cover from its own balance is earmarked out of checking on
the last checking payday before the bill is due, and moved across. So a
savings account never reads as short when the money is simply waiting to be
moved, and checking shows that money as spoken for from the day it lands.

A savings account can also be given a set amount every payday on top of that
(Account.save_per_paycheck). What has built up from it is reserved: a bill's
earmark is worked out as if that money were not there, so the savings grow
rather than making the next earmark smaller. If the transfer was not made,
the next earmark asks for it. When payroll sends it there directly
(Account.save_deposit_since), it arrives as savings without touching
checking, whose paychecks are that much smaller. Payments are posted before
money in on the same day — a deposit landing that morning is not a safe
thing to lean on. The planner reads its low points from here, so the ledger
and the plan cannot disagree.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Account, Bill, RecurringStream, Transaction
from ..schemas import LedgerAccount, LedgerEntry, LedgerResponse, Paycheck
from .bills import account_label, build_upcoming, clean_name
from .schedule import PLAID_FREQUENCIES, occurrences

CHECKING = "checking"
_DEBT_TYPES = {"credit", "loan"}


def balance_of(account: Account) -> Decimal | None:
    # Available, not current: it is the live figure the bank itself shows.
    # Chase's "current" can lag well behind it (posted items only), so it is
    # only a fallback for banks that report no available balance.
    if account.available_balance is not None:
        return account.available_balance
    return account.current_balance


def _is_paycheck(stream: RecurringStream) -> bool:
    # INCOME_WAGES is Plaid's detailed category for payroll; the description
    # check catches payroll Plaid filed elsewhere. Interest, refunds and
    # transfers in are not paychecks.
    return stream.category_detailed == "INCOME_WAGES" or "payroll" in (
        stream.description or ""
    ).lower()


def _is_transfer_in(stream: RecurringStream, accounts: dict[str, Account]) -> bool:
    # Money moved into a bank account: from another of the user's accounts
    # (the matching outflow is already counted on that side, so the pair nets
    # to zero) or from outside, like a Venmo cash-out, which is real money in.
    account = accounts.get(stream.account_id)
    return (
        stream.category_primary == "TRANSFER_IN"
        and account is not None
        and account.type == "depository"
    )


# How early a deposit can land and still be the one Plaid predicted.
_EARLY_BY = timedelta(days=4)


async def _already_landed(
    session: AsyncSession,
    stream: RecurringStream,
    account: Account | None,
    on: date,
    today: date,
) -> bool:
    """Whether a deposit predicted for ``on`` is already in the balance.

    Plaid keeps predicting a deposit until its transaction posts, which can
    trail the money itself by a day or more. Either sign means it is here:
    the deposit has posted in the last few days, or, on the day itself, the
    bank shows money pending in — available above current, as Chase does
    with a paycheck it has not yet posted. Counting it again would add the
    same paycheck to the balance twice.
    """
    name = clean_name(stream.description or "")
    if name:
        # Names are encrypted, so matched here rather than in SQL.
        names = (
            await session.scalars(
                select(Transaction.name).where(
                    Transaction.account_id == stream.account_id,
                    Transaction.amount < 0,
                    Transaction.date >= on - _EARLY_BY,
                )
            )
        ).all()
        if any(n and n.lower().startswith(name.lower()) for n in names):
            return True
    return bool(
        account is not None
        and on == today
        and account.available_balance is not None
        and account.current_balance is not None
        and account.available_balance > account.current_balance
    )


async def _inflows(
    session: AsyncSession, accounts: dict[str, Account], today: date, end: date
) -> tuple[list[Paycheck], list[Paycheck]]:
    """Projected paychecks, and projected transfers in, each by date."""
    streams = (
        await session.scalars(
            select(RecurringStream).where(
                RecurringStream.direction == "inflow",
                RecurringStream.is_active.is_(True),
                RecurringStream.hidden.is_(False),
                RecurringStream.predicted_next_date.is_not(None),
            )
        )
    ).all()
    paychecks, transfers = [], []
    for stream in streams:
        if stream.average_amount is None:
            continue
        landing = accounts.get(stream.account_id)
        if landing is not None and not landing.in_plan:
            # Money into an account left out of the plan is not the user's.
            continue
        if _is_paycheck(stream):
            if landing is not None and landing.save_per_paycheck and landing.save_deposit_since:
                # The savings part of a split paycheck, once Plaid detects it:
                # _savings already adds it, as savings rather than bill money.
                continue
            into, fallback = paychecks, "Paycheck"
        elif _is_transfer_in(stream, accounts):
            into, fallback = transfers, "Transfer in"
        else:
            continue
        frequency = PLAID_FREQUENCIES.get(stream.frequency or "", "once")
        if stream.frequency == "SEMI_MONTHLY":
            frequency = "semi_monthly"
        account = accounts.get(stream.account_id)
        for on in occurrences(stream.predicted_next_date, frequency, end):
            if on < today:
                continue
            if on <= today + _EARLY_BY and await _already_landed(
                session, stream, account, on, today
            ):
                continue
            into.append(
                Paycheck(
                    name=clean_name(stream.merchant_name or stream.description or fallback),
                    date=on,
                    # Inflows arrive negative under Plaid's sign convention.
                    amount=abs(stream.average_amount),
                    account=account_label(account) if account else None,
                    account_id=stream.account_id,
                    stream_id=stream.stream_id,
                )
            )
    return (
        sorted(paychecks, key=lambda p: p.date),
        sorted(transfers, key=lambda p: p.date),
    )


async def _split_paychecks(
    session: AsyncSession, accounts: dict[str, Account], paychecks: list[Paycheck]
) -> None:
    """Take savings payroll deposits directly out of the checking paychecks.

    Plaid's average still leans on full paychecks for months after the split
    starts. So a paycheck is what recent split ones came to, once any have
    landed, and until then the average less the savings.
    """
    split = [
        a
        for a in accounts.values()
        if a.in_plan and a.save_per_paycheck and a.save_deposit_since
    ]
    if not split:
        return
    by_day: dict[date, list[Paycheck]] = {}
    for p in paychecks:
        landing = accounts.get(p.account_id or "")
        if landing is None or landing.subtype == CHECKING:
            by_day.setdefault(p.date, []).append(p)
    for on, same_day in by_day.items():
        active = [a for a in split if a.save_deposit_since <= on]
        if not active:
            continue
        # The savings come once a payday, so out of one paycheck: the main one.
        p = max(same_day, key=lambda p: p.amount)
        stream = await session.get(RecurringStream, p.stream_id)
        name = clean_name(stream.description or "").lower()
        landed = [
            -amount
            for amount, txn_name in (
                await session.execute(
                    select(Transaction.amount, Transaction.name)
                    .where(
                        Transaction.account_id == p.account_id,
                        Transaction.amount < 0,
                        Transaction.date >= max(a.save_deposit_since for a in active),
                    )
                    .order_by(Transaction.date.desc())
                )
            ).all()
            if name and (txn_name or "").lower().startswith(name)
        ][:3]
        if landed:
            p.amount = (sum(landed) / len(landed)).quantize(Decimal("0.01"))
        else:
            p.amount = max(p.amount - sum(a.save_per_paycheck for a in active), Decimal("0"))


async def reserved_in(session: AsyncSession, account: Account) -> Decimal:
    """Savings set aside in an account so far, which its bills may not use."""
    if not account.save_per_paycheck or account.reserved_since is None:
        return account.reserved_base
    streams = (
        await session.scalars(
            select(RecurringStream).where(
                RecurringStream.direction == "inflow", RecurringStream.hidden.is_(False)
            )
        )
    ).all()
    checking = set(
        (
            await session.scalars(
                select(Account.account_id).where(
                    Account.type == "depository",
                    Account.subtype == CHECKING,
                    Account.in_plan.is_(True),
                )
            )
        ).all()
    )
    names = {
        clean_name(s.description or "").lower()
        for s in streams
        if _is_paycheck(s) and s.account_id in checking
    } - {""}
    landed = (
        await session.execute(
            select(Transaction.date, Transaction.name).where(
                Transaction.account_id.in_(checking),
                Transaction.amount < 0,
                Transaction.date > account.reserved_since,
            )
        )
    ).all()
    # By day, as the ledger adds it: two paychecks on one day are one payday.
    paydays = {on for on, name in landed if name and name.lower().startswith(tuple(names))}
    return account.reserved_base + account.save_per_paycheck * len(paydays)


def _savings(
    entries: list[tuple[tuple, LedgerEntry]], books: dict[str, "_Book"]
) -> list[tuple[tuple, LedgerEntry]]:
    """The set amount reaching savings on each checking payday, after that
    day's paycheck and earmarks: moved from checking, or sent by payroll."""
    paydays: dict[date, LedgerEntry] = {}
    for _, e in entries:
        if e.kind == "paycheck" and e.to_key == CHECKING:
            if e.date not in paydays or e.amount > paydays[e.date].amount:
                paydays[e.date] = e
    out = []
    for key, book in books.items():
        a = book.account
        if not a.save_per_paycheck:
            continue
        for on, paycheck in sorted(paydays.items()):
            direct = a.save_deposit_since is not None and a.save_deposit_since <= on
            entry = LedgerEntry(
                date=on,
                kind="save",
                name=f"{paycheck.name} (Savings)" if direct else "Extra savings",
                amount=a.save_per_paycheck,
                from_key=None if direct else CHECKING,
                to_key=key,
            )
            out.append(((on, 3), entry))
    return out


class _Book:
    def __init__(self, key: str, name: str, kind: str, start: Decimal, today: date):
        self.account = LedgerAccount(
            key=key,
            name=name,
            kind=kind,
            start_balance=start,
            end_balance=start,
            low_point=start if kind == "cash" else None,
            low_point_date=today if kind == "cash" else None,
        )

    def post(self, delta: Decimal, on: date) -> Decimal:
        a = self.account
        a.end_balance += delta
        if a.kind == "cash" and a.end_balance < a.low_point:
            a.low_point, a.low_point_date = a.end_balance, on
        return a.end_balance


def _earmarks(
    entries: list[tuple[tuple, LedgerEntry]], books: dict[str, "_Book"], today: date
) -> list[tuple[tuple, LedgerEntry]]:
    """Checking money to set aside for bills drawn from other bank accounts.

    Each non-checking bank account is walked through its own payments and
    money in, in posting order. Before a payment it cannot cover, the gap is
    earmarked from checking on the last checking payday before the due date
    — or today, when no payday comes first — and moved across. Only the gap:
    money already moved, or already sitting there, needs no earmark.
    """
    paydays = sorted(
        {e.date for _, e in entries if e.kind == "paycheck" and e.to_key == CHECKING}
    )
    out = []
    for key, book in books.items():
        if book.account.kind != "cash" or key == CHECKING:
            continue
        # Reserved savings are not there for bills to use.
        balance = book.account.start_balance - book.account.reserved
        own = sorted(
            ((k, e) for k, e in entries if key in (e.from_key, e.to_key)),
            key=lambda ke: ke[0],
        )
        for _, e in own:
            if e.amount is None or (e.payment and e.payment.paid):
                continue
            if e.to_key == key:
                balance += e.amount
                continue
            need = e.amount - balance
            if need > 0:
                on = max((d for d in paydays if d < e.date), default=today)
                on = max(on, today)
                earmark = LedgerEntry(
                    date=on,
                    kind="earmark",
                    name=f"For {e.name}",
                    amount=need,
                    from_key=CHECKING,
                    to_key=key,
                )
                # On a payday it follows that day's paycheck; on the bill's own
                # day (nothing earlier to fund it from) it goes first.
                out.append(((on, 2 if on < e.date else -1), earmark))
                balance += need
            balance -= e.amount
    return out


async def build_ledger(session: AsyncSession, today: date, days: int) -> LedgerResponse:
    accounts = {
        a.account_id: a for a in (await session.scalars(select(Account))).all()
    }
    upcoming = await build_upcoming(session, today, days)
    end = upcoming.end
    paychecks, transfers = await _inflows(session, accounts, today, end)
    await _split_paychecks(session, accounts, paychecks)

    books: dict[str, _Book] = {}
    checking = [
        a
        for a in accounts.values()
        if a.type == "depository"
        and a.subtype == "checking"
        and a.in_plan
        and balance_of(a) is not None
    ]
    books[CHECKING] = _Book(
        CHECKING,
        account_label(checking[0]) if len(checking) == 1 else "Checking",
        "cash",
        sum((balance_of(a) for a in checking), Decimal("0")),
        today,
    )
    for a in accounts.values():
        if not a.in_plan:
            continue
        if a.type == "depository" and a.subtype != "checking" and balance_of(a) is not None:
            book = _Book(a.account_id, account_label(a), "cash", balance_of(a), today)
            book.account.reserved = await reserved_in(session, a)
            book.account.save_per_paycheck = a.save_per_paycheck or None
            book.account.save_deposit_since = a.save_deposit_since
            books[a.account_id] = book
        elif a.type in _DEBT_TYPES and a.current_balance is not None:
            # Plaid's current balance on a card or loan is what is owed.
            books[a.account_id] = _Book(
                a.account_id, account_label(a), "debt", a.current_balance, today
            )
    for bill in (
        await session.scalars(
            select(Bill).where(Bill.active.is_(True), Bill.balance.is_not(None))
        )
    ).all():
        books[f"bill:{bill.id}"] = _Book(f"bill:{bill.id}", bill.name, "debt", bill.balance, today)

    def cash_key(account_id: str | None) -> str:
        # Anything not tracked on its own is checking: unassigned payments,
        # checking itself, and a bank account with no balance to project.
        book = books.get(account_id or "")
        return account_id if book and book.account.kind == "cash" else CHECKING

    entries: list[tuple[tuple, LedgerEntry]] = []
    for p in upcoming.payments:
        entry = LedgerEntry(
            date=p.due_date, kind="payment", name=p.name, amount=p.amount, payment=p
        )
        if p.pay_from == "card":
            # Charged to a card: what is owed on it goes up, if it is tracked.
            entry.from_key = p.pay_from_account_id if p.pay_from_account_id in books else None
        else:
            entry.from_key = cash_key(p.pay_from_account_id)
        if p.source == "card" and p.ref_id in books:
            entry.to_key = p.ref_id
        elif p.pays_account_id in books:
            # A detected payment kept in place of a card's own row.
            entry.to_key = p.pays_account_id
        elif p.source == "bill" and f"bill:{p.ref_id}" in books:
            entry.to_key = f"bill:{p.ref_id}"
        entries.append(((p.due_date, 0), entry))
    for kind, inflows in (("paycheck", paychecks), ("transfer", transfers)):
        for c in inflows:
            entry = LedgerEntry(
                date=c.date,
                kind=kind,
                name=c.name,
                amount=c.amount,
                inflow=c,
                to_key=cash_key(c.account_id),
            )
            entries.append(((c.date, 1), entry))
    # Earmarks first, so they do not see the extra savings as bill money.
    entries += _earmarks(entries, books, today)
    entries += _savings(entries, books)
    entries.sort(key=lambda e: e[0])

    out = []
    for _, entry in entries:
        # Already paid, or an unknown amount: shown, but nothing moves.
        moves = entry.amount is not None and not (entry.payment and entry.payment.paid)
        for side in ("from", "to"):
            key = getattr(entry, f"{side}_key")
            if key is None:
                continue
            book = books[key]
            setattr(entry, f"{side}_name", book.account.name)
            setattr(entry, f"{side}_before", book.account.end_balance)
            if not moves:
                # Shown holding steady, so the balance reads through every row.
                setattr(entry, f"{side}_balance", book.account.end_balance)
                continue
            # Cash goes down when money leaves and up when it arrives; a debt
            # goes up when charged and down when paid.
            if book.account.kind == "cash":
                delta = -entry.amount if side == "from" else entry.amount
            else:
                delta = entry.amount if side == "from" else -entry.amount
            setattr(entry, f"{side}_balance", book.post(delta, entry.date))
        out.append(entry)

    return LedgerResponse(
        start=today,
        end=end,
        accounts=[b.account for b in books.values()],
        entries=out,
        paychecks=paychecks,
        transfers_in=transfers,
    )
