"""Fold an old Plaid Item into a new one for the same bank.

Linking a bank again from scratch, rather than repairing the connection in
Link's update mode, gives a brand-new Item: new ``item_id``, new
``account_id``s and new ``transaction_id``s for the same money. Left alone,
every account, paycheck and payment at that bank shows up twice.

``merge_items`` makes the new Item the only copy:

* accounts are paired by mask (and type), plus any pairs given by hand, for
  a card the bank replaced with a new number;
* the user's own settings move over: nicknames, in-plan, rates, autopay,
  promos, pay-from choices, hidden or tagged recurring streams, planned
  payments, category overrides;
* history older than the new Item's moves onto the new accounts; where both
  Items carry the same transaction, the new copy is kept;
* the old Item and anything left on it are deleted.

An old account with no partner is dropped, or with ``keep_unmatched`` moved
onto the new Item as it stands, out of the plan, since nothing will refresh
its balance again.

The caller commits, and removes the old Item at Plaid afterwards.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import (
    Account,
    AlertedTransaction,
    Bill,
    CategoryOverride,
    Item,
    PlannedPayment,
    RecurringStream,
    Transaction,
)

log = logging.getLogger("hench.relink")

# Account columns only the user writes; sync never touches them.
_ACCOUNT_SETTINGS = (
    "nickname",
    "in_plan",
    "apr_override",
    "autopay_amount",
    "payment_hidden",
    "promo_apr",
    "promo_ends_on",
    "promo_balance",
    "promo_deferred_interest",
)
_STREAM_SETTINGS = ("hidden", "not_duplicate", "commitment")


@dataclass
class MergeReport:
    old_item_id: str
    new_item_id: str
    pairs: dict[str, str] = field(default_factory=dict)  # old mask -> new mask
    unmatched: list[str] = field(default_factory=list)  # old masks
    moved_history: int = 0
    duplicates_dropped: int = 0
    pending_dropped: int = 0
    overlap_kept: int = 0
    streams_carried: int = 0
    overrides_carried: int = 0
    # Streams the user had hidden or tagged that the new Item does not have
    # (yet: Plaid finds streams from the history it holds).
    streams_lost: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return (
            f"merge {self.old_item_id[:8]} -> {self.new_item_id[:8]}: "
            f"pairs={self.pairs} unmatched={self.unmatched} "
            f"history moved={self.moved_history} duplicates dropped={self.duplicates_dropped} "
            f"stale pending dropped={self.pending_dropped} "
            f"overlap kept (only on old)={self.overlap_kept} "
            f"stream settings carried={self.streams_carried} "
            f"overrides carried={self.overrides_carried} "
            f"stream settings with no new stream={self.streams_lost}"
        )


def _pair_accounts(
    old: list[Account], new: list[Account], by_hand: dict[str, str]
) -> dict[str, Account]:
    """old account_id -> its new account."""
    new_by_mask = {(a.mask, a.type): a for a in new}
    new_by_mask_only = {a.mask: a for a in new}
    pairs: dict[str, Account] = {}
    taken: set[str] = set()
    for a in old:
        partner = None
        if a.mask in by_hand:
            partner = new_by_mask_only.get(by_hand[a.mask])
            if partner is None:
                raise ValueError(f"no account ending {by_hand[a.mask]} on the new item")
        elif a.mask:
            partner = new_by_mask.get((a.mask, a.type))
        if partner is None:
            continue
        if partner.account_id in taken:
            raise ValueError(f"two old accounts pair with the one ending {partner.mask}")
        taken.add(partner.account_id)
        pairs[a.account_id] = partner
    return pairs


def _key(name: str | None) -> str:
    return " ".join((name or "").lower().split())


async def merge_items(
    session: AsyncSession,
    old_item_id: str,
    new_item_id: str,
    by_hand: dict[str, str] | None = None,
    keep_unmatched: bool = False,
) -> MergeReport:
    if old_item_id == new_item_id:
        raise ValueError("an item cannot be merged into itself")
    old_item = await session.get(Item, old_item_id)
    new_item = await session.get(Item, new_item_id)
    if old_item is None or new_item is None:
        raise ValueError("unknown item")
    report = MergeReport(old_item_id, new_item_id)

    old_accounts = (
        await session.scalars(select(Account).where(Account.item_id == old_item_id))
    ).all()
    new_accounts = (
        await session.scalars(select(Account).where(Account.item_id == new_item_id))
    ).all()
    pairs = _pair_accounts(old_accounts, new_accounts, by_hand or {})
    remap = {old_id: new.account_id for old_id, new in pairs.items()}
    report.pairs = {
        a.mask: pairs[a.account_id].mask for a in old_accounts if a.account_id in pairs
    }
    unmatched = [a for a in old_accounts if a.account_id not in pairs]
    report.unmatched = [a.mask for a in unmatched]

    # --- Account settings ---------------------------------------------------
    for old in old_accounts:
        new = pairs.get(old.account_id)
        if new is None:
            continue
        for col in _ACCOUNT_SETTINGS:
            setattr(new, col, getattr(old, col))
        if old.pay_from_account_id:
            new.pay_from_account_id = remap.get(old.pay_from_account_id, old.pay_from_account_id)
    await session.flush()
    for old_id, new_id in remap.items():
        # Anything else drawn from an old account is drawn from its partner.
        await session.execute(
            update(Account).where(Account.pay_from_account_id == old_id).values(pay_from_account_id=new_id)
        )
        await session.execute(
            update(Bill).where(Bill.pay_from_account_id == old_id).values(pay_from_account_id=new_id)
        )

    # --- Planned payments on a card or loan -----------------------------------
    for old_id, new_id in remap.items():
        taken = set(
            (
                await session.scalars(
                    select(PlannedPayment.due_date).where(PlannedPayment.account_id == new_id)
                )
            ).all()
        )
        for plan in (
            await session.scalars(select(PlannedPayment).where(PlannedPayment.account_id == old_id))
        ).all():
            if plan.due_date in taken:
                await session.delete(plan)
            else:
                plan.account_id = new_id

    # --- Recurring streams: carry the user's choices -------------------------
    new_streams: dict[tuple, list[RecurringStream]] = defaultdict(list)
    for s in (
        await session.scalars(select(RecurringStream).where(RecurringStream.item_id == new_item_id))
    ).all():
        new_streams[(s.account_id, s.direction, _key(s.description))].append(s)
    for s in (
        await session.scalars(select(RecurringStream).where(RecurringStream.item_id == old_item_id))
    ).all():
        if s.account_id not in remap:
            continue
        matches = new_streams.get((remap[s.account_id], s.direction, _key(s.description)), [])
        if not matches:
            if any(getattr(s, c) not in (None, False) for c in _STREAM_SETTINGS):
                report.streams_lost.append(s.description or s.stream_id)
            continue
        # Each new stream stands for one old one (two GreenSky loans, say).
        partner = matches.pop(0)
        if any(getattr(s, c) not in (None, False) for c in _STREAM_SETTINGS):
            for c in _STREAM_SETTINGS:
                setattr(partner, c, getattr(s, c))
            report.streams_carried += 1
        taken = set(
            (
                await session.scalars(
                    select(PlannedPayment.due_date).where(PlannedPayment.stream_id == partner.stream_id)
                )
            ).all()
        )
        for plan in (
            await session.scalars(select(PlannedPayment).where(PlannedPayment.stream_id == s.stream_id))
        ).all():
            if plan.due_date in taken:
                await session.delete(plan)
            else:
                plan.stream_id = partner.stream_id
    await session.flush()

    # --- Transactions -------------------------------------------------------
    new_txns: dict[tuple, list[Transaction]] = defaultdict(list)
    for t in (
        await session.scalars(
            select(Transaction).where(
                Transaction.item_id == new_item_id, Transaction.pending.is_(False)
            )
        )
    ).all():
        new_txns[(t.account_id, t.date, t.amount)].append(t)
    overrides = {
        o.transaction_id: o
        for o in (
            await session.scalars(
                select(CategoryOverride)
                .join(Transaction, Transaction.transaction_id == CategoryOverride.transaction_id)
                .where(Transaction.item_id.in_([old_item_id, new_item_id]))
            )
        ).all()
    }
    alerted = set(
        (
            await session.scalars(
                select(AlertedTransaction.transaction_id).where(
                    AlertedTransaction.transaction_id.in_(
                        select(Transaction.transaction_id).where(Transaction.item_id == old_item_id)
                    )
                )
            )
        ).all()
    )
    since = await session.scalar(
        select(func.min(Transaction.date)).where(Transaction.item_id == new_item_id)
    )

    move: dict[str, list[str]] = defaultdict(list)  # new account_id -> old txn ids
    drop: list[str] = []
    seen: list[str] = []  # new txns whose old twin was already alerted on
    for t in (
        await session.scalars(
            select(Transaction)
            .where(Transaction.item_id == old_item_id, Transaction.account_id.in_(list(remap)))
            .order_by(Transaction.date, Transaction.transaction_id)
        )
    ).all():
        new_account = remap[t.account_id]
        if since is not None and t.date >= since:
            if t.pending:
                # Long since posted or dropped; the new Item has the current state.
                drop.append(t.transaction_id)
                report.pending_dropped += 1
                continue
            candidates = new_txns.get((new_account, t.date, t.amount), [])
            if candidates:
                same_name = [c for c in candidates if _key(c.name) == _key(t.name)]
                twin = (same_name or candidates)[0]
                candidates.remove(twin)
                drop.append(t.transaction_id)
                report.duplicates_dropped += 1
                old_override = overrides.get(t.transaction_id)
                if old_override is not None and twin.transaction_id not in overrides:
                    old_override.transaction_id = twin.transaction_id
                    overrides[twin.transaction_id] = old_override
                    report.overrides_carried += 1
                if t.transaction_id in alerted:
                    seen.append(twin.transaction_id)
                continue
            report.overlap_kept += 1
        else:
            report.moved_history += 1
        move[new_account].append(t.transaction_id)
    await session.flush()

    for new_account, ids in move.items():
        await session.execute(
            update(Transaction)
            .where(Transaction.transaction_id.in_(ids))
            .values(account_id=new_account, item_id=new_item_id)
        )
    if drop:
        await session.execute(delete(Transaction).where(Transaction.transaction_id.in_(drop)))
    if seen:
        # So a budget alert does not go out a second time for the same charge.
        await session.execute(
            pg_insert(AlertedTransaction)
            .values([{"transaction_id": tid} for tid in seen])
            .on_conflict_do_nothing()
        )

    # --- Accounts with no partner -------------------------------------------
    if keep_unmatched:
        for a in unmatched:
            # Nothing will refresh its balance again; keep it out of the plan.
            a.in_plan = False
            a.item_id = new_item_id
            await session.flush()
            for model in (Transaction, RecurringStream):
                await session.execute(
                    update(model).where(model.account_id == a.account_id).values(item_id=new_item_id)
                )

    # --- The old Item, and what is left on it --------------------------------
    await session.flush()
    session.expunge_all()
    await session.execute(delete(Item).where(Item.item_id == old_item_id))
    await session.flush()
    log.info("%s", report)
    return report


async def same_bank_items(session: AsyncSession, item: Item) -> list[Item]:
    """The user's other Items at the same bank as ``item``."""
    if not item.institution_id:
        return []
    return list(
        (
            await session.scalars(
                select(Item).where(
                    Item.institution_id == item.institution_id,
                    Item.item_id != item.item_id,
                )
            )
        ).all()
    )
