"""Monthly Sankey cash-flow data + helpers for the month/category selectors."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..db import get_session
from ..models import Transaction
from ..schemas import CategoryChoice, CategoryChoices, SankeyResponse
from ..services.groups import choices
from ..services.sankey import UNCATEGORIZED, build_sankey, effective

router = APIRouter(tags=["sankey"])


@router.get("/sankey", response_model=SankeyResponse)
async def sankey(
    month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$"),
    session: AsyncSession = Depends(get_session),
) -> SankeyResponse:
    if month is None:
        month = date.today().strftime("%Y-%m")
    return await build_sankey(session, month)


@router.get("/sankey/months", response_model=list[str])
async def available_months(
    session: AsyncSession = Depends(get_session),
) -> list[str]:
    """Distinct 'YYYY-MM' that have transactions, newest first."""
    col = func.to_char(Transaction.date, "YYYY-MM")
    rows = (
        await session.scalars(select(distinct(col)).order_by(col.desc()))
    ).all()
    return list(rows)


@router.get("/categories", response_model=list[CategoryChoices])
async def categories(session: AsyncSession = Depends(get_session)) -> list[CategoryChoices]:
    """What a transaction can be filed under or filtered by, named and grouped
    as in the chart, with any others in use."""
    txns = await session.scalars(select(Transaction).options(selectinload(Transaction.override)))
    seen = {effective(t) for t in txns}
    return [
        CategoryChoices(
            group=group,
            items=[
                CategoryChoice(label=label, category_primary=primary, category_detailed=detailed)
                for label, primary, detailed in items
            ],
        )
        for group, items in choices({c for c in seen if c[0] != UNCATEGORIZED})
    ]
