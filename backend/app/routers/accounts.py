"""Accounts with balances, and the recurring streams behind bills and paydays.

These are the read side of what services.enrich snapshots during sync, plus
the edits the user makes on top of Plaid's data: account nicknames, which
bank account pays a card or loan, its rate and any promo, the amount
chosen for one of its payments, savings set aside each payday, and hiding a detected stream. Sync never
writes any of them. Combining them into a dated timeline is services.bills' job, not this router's.
"""
from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..models import Account, Item, PlannedPayment, RecurringStream
from ..schemas import (
    AccountOut,
    AccountUpdate,
    PaymentPlanIn,
    RecurringStreamOut,
    RecurringStreamUpdate,
)
from ..services.bills import plan_drift
from ..services.ledger import reserved_in

router = APIRouter(tags=["accounts"])


def _account_out(account: Account, institution_name: str | None) -> AccountOut:
    return AccountOut.model_validate(
        {
            **{
                k: getattr(account, k)
                for k in AccountOut.model_fields
                if k not in ("institution_name", "liability")
            },
            "institution_name": institution_name,
            "liability": account.liability,
        }
    )


@router.get("/accounts", response_model=list[AccountOut])
async def list_accounts(
    session: AsyncSession = Depends(get_session),
) -> list[AccountOut]:
    """Every linked account with its latest balance snapshot.

    ``current_balance`` follows Plaid's sign convention, which flips by
    account type: on a depository account it is what you hold, on a credit
    account it is what you owe.
    """
    rows = (
        await session.execute(
            select(Account, Item.institution_name)
            .join(Item, Account.item_id == Item.item_id)
            .options(selectinload(Account.liability))
        )
    ).all()
    # Names are encrypted, so sorted here rather than in SQL.
    rows = sorted(rows, key=lambda r: ((r[1] or "").lower(), (r[0].name or "").lower()))
    return [_account_out(account, institution_name) for account, institution_name in rows]


@router.patch("/accounts/{account_id}", response_model=AccountOut)
async def update_account(
    account_id: str,
    body: AccountUpdate,
    session: AsyncSession = Depends(get_session),
) -> AccountOut:
    """Rename an account; for a card or loan, pick the bank account that pays
    it, override its APR, set a fixed autopay, or record a promotional rate.

    Those are the only edits; the rest is Plaid's.
    """
    row = (
        await session.execute(
            select(Account, Item.institution_name)
            .join(Item, Account.item_id == Item.item_id)
            .options(selectinload(Account.liability))
            .where(Account.account_id == account_id)
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Account not found")
    account, institution_name = row
    changes = body.model_dump(exclude_unset=True)
    if "nickname" in changes:
        account.nickname = (body.nickname or "").strip() or None
    if changes.get("in_plan") is not None:
        account.in_plan = body.in_plan
    if "save_per_paycheck" in changes or "save_deposit_since" in changes or (
        changes.get("reserved") is not None
    ):
        if account.type != "depository" or account.subtype == "checking":
            raise HTTPException(
                status_code=422, detail="Set savings aside in a bank account other than checking"
            )
        if "save_deposit_since" in changes:
            account.save_deposit_since = body.save_deposit_since
        if "save_per_paycheck" in changes or body.reserved is not None:
            # Settle what has built up at the old amount before changing it.
            account.reserved_base = (
                body.reserved
                if body.reserved is not None
                else await reserved_in(session, account)
            )
            account.reserved_since = date.today()
        if "save_per_paycheck" in changes:
            account.save_per_paycheck = body.save_per_paycheck or None
    if "pay_from_account_id" in changes:
        source_id = body.pay_from_account_id
        if source_id is not None:
            if account.type not in ("credit", "loan"):
                raise HTTPException(
                    status_code=422, detail="Only a card or loan is paid from another account"
                )
            source = await session.get(Account, source_id)
            if source is None or source.type != "depository":
                raise HTTPException(
                    status_code=422, detail="Pay from must be a linked bank account"
                )
        account.pay_from_account_id = source_id
    rate_fields = {
        k: v
        for k, v in changes.items()
        if k in ("apr_override", "autopay_amount", "autopay_full", "payment_hidden",
                 "promo_apr", "promo_ends_on", "promo_balance", "promo_deferred_interest")
    }
    if rate_fields:
        if account.type not in ("credit", "loan"):
            raise HTTPException(
                status_code=422, detail="Rates, autopay and promos are for cards and loans"
            )
        if changes.get("autopay_full") and account.type != "credit":
            raise HTTPException(status_code=422, detail="Only a card has a statement to pay in full")
        for field, value in rate_fields.items():
            # Flags cannot be null, only turned off.
            flag = field in ("promo_deferred_interest", "payment_hidden", "autopay_full")
            setattr(account, field, bool(value) if flag else value)
    await session.flush()
    return _account_out(account, institution_name)


@router.get("/recurring", response_model=list[RecurringStreamOut])
async def list_recurring(
    direction: str | None = Query(
        default=None,
        pattern="^(inflow|outflow)$",
        description="inflow for paydays, outflow for bills and subscriptions",
    ),
    active_only: bool = True,
    include_hidden: bool = False,
    session: AsyncSession = Depends(get_session),
) -> list[RecurringStream]:
    """Detected recurring streams.

    Empty until Plaid has enough history to detect anything — it needs roughly
    90 days and at least two occurrences of a stream, so a freshly linked Item
    returns nothing here for a while.
    """
    stmt = select(RecurringStream)
    if direction:
        stmt = stmt.where(RecurringStream.direction == direction)
    if active_only:
        stmt = stmt.where(RecurringStream.is_active.is_(True))
    if not include_hidden:
        stmt = stmt.where(RecurringStream.hidden.is_(False))
    streams = (await session.scalars(stmt)).all()
    # Descriptions are encrypted, so sorted here rather than in SQL.
    return sorted(
        streams,
        key=lambda s: (
            s.predicted_next_date is None,
            s.predicted_next_date or date.min,
            (s.description or "").lower(),
        ),
    )


@router.patch("/recurring/{stream_id}", response_model=RecurringStreamOut)
async def update_recurring(
    stream_id: str,
    body: RecurringStreamUpdate,
    session: AsyncSession = Depends(get_session),
) -> RecurringStream:
    """Hide or unhide a detected stream on the upcoming timeline, or mark it
    as debt, essential or optional."""
    stream = await session.get(RecurringStream, stream_id)
    if stream is None:
        raise HTTPException(status_code=404, detail="Recurring stream not found")
    changes = body.model_dump(exclude_unset=True)
    if changes.get("hidden") is not None:
        stream.hidden = body.hidden
    if changes.get("not_duplicate") is not None:
        stream.not_duplicate = body.not_duplicate
    if "commitment" in changes:
        stream.commitment = body.commitment
    await session.flush()
    await session.refresh(stream)
    return stream


@router.put("/payment-plans", status_code=204)
async def set_payment_plan(
    body: PaymentPlanIn,
    session: AsyncSession = Depends(get_session),
) -> None:
    """Choose the amount for one card or loan payment, by its due date; null
    goes back to the usual amount (autopay, else the last amount paid).

    Only that payment changes. An amount chosen before for the same payment,
    under a due date Plaid has since moved a day or two, is replaced.
    """
    if body.source == "card":
        account = await session.get(Account, body.ref_id)
        if account is None or account.type not in ("credit", "loan"):
            raise HTTPException(status_code=404, detail="Card or loan not found")
        column, drift = PlannedPayment.account_id, plan_drift("MONTHLY")
    else:
        stream = await session.get(RecurringStream, body.ref_id)
        if stream is None:
            raise HTTPException(status_code=404, detail="Recurring stream not found")
        column, drift = PlannedPayment.stream_id, plan_drift(stream.frequency)
    await session.execute(
        delete(PlannedPayment).where(
            column == body.ref_id,
            PlannedPayment.due_date.between(
                body.due_date - timedelta(days=drift), body.due_date + timedelta(days=drift)
            ),
        )
    )
    if body.amount is not None:
        plan = PlannedPayment(due_date=body.due_date, amount=body.amount)
        setattr(plan, column.key, body.ref_id)
        session.add(plan)
    await session.flush()
