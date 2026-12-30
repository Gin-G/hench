"""Category rules: file everything from a merchant under one category.

Any change is applied to every transaction straight away, past ones too, so
what is listed is always what the rules say. Categories set by hand stay.
"""
from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..db import get_session
from ..models import Rule, Transaction
from ..schemas import RuleChange, RuleIn, RuleMatches, RuleOut
from ..services.groups import place_of
from ..services.rules import CompiledRule, recategorize

router = APIRouter(prefix="/rules", tags=["rules"])


def _text(name: str | None, merchant: str | None) -> str:
    return " ".join(filter(None, [merchant, name]))


async def _listed(session: AsyncSession) -> list[RuleOut]:
    rules = (await session.scalars(select(Rule).order_by(Rule.priority, Rule.id))).all()
    compiled = {r.id: CompiledRule(r.pattern, r.match_type, "", None, 0) for r in rules if r.enabled}
    counts: Counter[int] = Counter()
    for name, merchant in (
        await session.execute(select(Transaction.name, Transaction.merchant_name))
    ).all():
        text = _text(name, merchant)
        first = next((i for i, c in compiled.items() if text and c.matches(text)), None)
        if first is not None:
            counts[first] += 1
    return [
        RuleOut(
            id=r.id,
            pattern=r.pattern,
            match_type=r.match_type,
            category_primary=r.category_primary,
            category_detailed=r.category_detailed,
            category_label=place_of(
                r.category_primary, r.category_detailed or r.category_primary
            )[1],
            enabled=r.enabled,
            count=counts[r.id],
        )
        for r in rules
    ]


@router.get("", response_model=list[RuleOut])
async def list_rules(session: AsyncSession = Depends(get_session)) -> list[RuleOut]:
    """In the order they are tried: the first match wins."""
    return await _listed(session)


@router.post("/matches", response_model=RuleMatches)
async def matches(body: RuleIn, session: AsyncSession = Depends(get_session)) -> RuleMatches:
    """What a rule would file, before making it. A POST to keep the merchant
    out of access logs."""
    rule = CompiledRule(body.pattern, body.match_type, "", None, 0)
    found = [
        t
        for t in (
            await session.scalars(
                select(Transaction)
                .options(selectinload(Transaction.override))
                .order_by(Transaction.date.desc())
            )
        ).all()
        if rule.matches(_text(t.name, t.merchant_name))
    ]
    names = list(dict.fromkeys(t.merchant_name or t.name for t in found))
    return RuleMatches(
        total=len(found),
        corrected=sum(t.override is not None for t in found),
        names=names[:8],
    )


@router.post("", response_model=RuleChange, status_code=201)
async def create_rule(body: RuleIn, session: AsyncSession = Depends(get_session)) -> RuleChange:
    same = [
        r
        for r in (await session.scalars(select(Rule))).all()
        if (r.pattern.lower(), r.match_type) == (body.pattern.lower(), body.match_type)
    ]
    # Tried before the ones already there, so the newest decision holds.
    first = await session.scalar(select(func.min(Rule.priority)))
    for old in same:
        await session.delete(old)
    session.add(Rule(**body.model_dump(), priority=100 if first is None else first - 1))
    changed = await recategorize(session)
    return RuleChange(rules=await _listed(session), changed=changed)


@router.delete("/{rule_id}", response_model=RuleChange)
async def delete_rule(rule_id: int, session: AsyncSession = Depends(get_session)) -> RuleChange:
    """What it filed goes back to the next rule that matches, or Plaid's."""
    rule = await session.get(Rule, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="Rule not found")
    await session.delete(rule)
    changed = await recategorize(session)
    return RuleChange(rules=await _listed(session), changed=changed)
