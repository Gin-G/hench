"""Transactions list (with filters) + inline category overrides."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..db import get_session
from ..models import CategoryOverride, Transaction
from ..schemas import (
    OverrideRequest,
    TransactionList,
    TransactionOut,
)
from ..services.groups import place_of
from ..services.sankey import UNCATEGORIZED, effective
from ..services.schedule import month_bounds

router = APIRouter(prefix="/transactions", tags=["transactions"])


# Plaid's own confidence levels under which a category is worth a look.
_UNSURE = {"LOW", "UNKNOWN"}


def _place(txn: Transaction) -> tuple[str, str]:
    """The group and item of the category in force."""
    return place_of(*effective(txn), txn.name)


def _to_out(txn: Transaction) -> TransactionOut:
    overridden = txn.override is not None
    primary, detailed = effective(txn)
    label = _place(txn)[1]
    if primary == UNCATEGORIZED:
        primary = detailed = None
    return TransactionOut(
        transaction_id=txn.transaction_id,
        account_id=txn.account_id,
        date=txn.date,
        amount=float(txn.amount),
        name=txn.name,
        merchant_name=txn.merchant_name,
        pending=txn.pending,
        category_primary=primary,
        category_detailed=detailed,
        category_label=label,
        pfc_primary=txn.pfc_primary,
        pfc_detailed=txn.pfc_detailed,
        is_overridden=overridden,
        # Only while Plaid's guess is what is shown.
        is_unsure=primary is not None
        and not overridden
        and primary == txn.pfc_primary
        and txn.pfc_confidence in _UNSURE,
    )


@router.get("", response_model=TransactionList)
async def list_transactions(
    month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$"),
    start: date | None = None,
    end: date | None = None,
    account_id: str | None = None,
    category: str | None = Query(None, description="an item of GET /categories"),
    group: str | None = Query(None, description="a group of GET /categories"),
    search: str | None = None,
    limit: int = Query(100, le=500),
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
) -> TransactionList:
    if month:
        start, end = month_bounds(month)

    conditions = []
    if start is not None:
        conditions.append(Transaction.date >= start)
    if end is not None:
        conditions.append(Transaction.date < end)
    if account_id:
        conditions.append(Transaction.account_id == account_id)
    base = select(Transaction).where(*conditions)
    ordered = base.options(selectinload(Transaction.override)).order_by(
        Transaction.date.desc(), Transaction.transaction_id
    )
    if search or category or group:
        # Names are encrypted, and what a category counts as is worked out in
        # services.groups, so these read every row the other filters leave and
        # match them here.
        needle = (search or "").lower()
        found = [
            t
            for t in (await session.scalars(ordered)).all()
            if (needle in (t.name or "").lower() or needle in (t.merchant_name or "").lower())
            and (not category or _place(t)[1] == category)
            and (not group or _place(t)[0] == group)
        ]
        return TransactionList(
            total=len(found), transactions=[_to_out(t) for t in found[offset : offset + limit]]
        )
    total = await session.scalar(select(func.count()).select_from(base.subquery()))
    txns = (await session.scalars(ordered.limit(limit).offset(offset))).all()
    return TransactionList(
        total=total or 0, transactions=[_to_out(t) for t in txns]
    )


@router.put("/{transaction_id}/category", response_model=TransactionOut)
async def set_override(
    transaction_id: str,
    body: OverrideRequest,
    session: AsyncSession = Depends(get_session),
) -> TransactionOut:
    txn = await session.get(
        Transaction, transaction_id, options=[selectinload(Transaction.override)]
    )
    if txn is None:
        raise HTTPException(status_code=404, detail="unknown transaction")
    if txn.override is None:
        txn.override = CategoryOverride(
            transaction_id=transaction_id,
            category_primary=body.category_primary,
            category_detailed=body.category_detailed,
        )
    else:
        txn.override.category_primary = body.category_primary
        txn.override.category_detailed = body.category_detailed
    await session.flush()
    return _to_out(txn)


@router.delete("/{transaction_id}/category", response_model=TransactionOut)
async def clear_override(
    transaction_id: str,
    session: AsyncSession = Depends(get_session),
) -> TransactionOut:
    txn = await session.get(
        Transaction, transaction_id, options=[selectinload(Transaction.override)]
    )
    if txn is None:
        raise HTTPException(status_code=404, detail="unknown transaction")
    if txn.override is not None:
        await session.delete(txn.override)
        txn.override = None
    await session.flush()
    return _to_out(txn)
