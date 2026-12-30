"""Sync triggers: Plaid webhook receiver + manual trigger; item listing.

A manual sync is the signed-in user's own Items. A webhook carries no user,
so the Item it names is looked up across users and synced as its owner.
"""
from __future__ import annotations

import asyncio
import json
import logging

import jwt
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import plaid_webhook as plaid_webhook_check
from .. import tenancy, users
from ..db import SessionLocal, get_session
from ..models import Item, User
from ..schemas import ItemOut, SyncResult
from ..services.sync import (
    NEEDS_LOGIN,
    ItemNeedsLogin,
    alert_safely,
    mark_needs_login,
    sync_item,
    sync_user,
)

log = logging.getLogger("hench.sync")
router = APIRouter(tags=["sync"])


@router.get("/items", response_model=list[ItemOut])
async def list_items(session: AsyncSession = Depends(get_session)) -> list[Item]:
    return list((await session.scalars(select(Item))).all())


@router.post("/sync", response_model=list[SyncResult])
async def trigger_sync(
    request: Request,
    item_id: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[SyncResult]:
    """Manual sync — all your items, or a single item if ``item_id`` is given."""
    if item_id:
        item = await session.get(Item, item_id)
        if item is None:
            return []
        bank = item.institution_name or "This bank"
        try:
            return [await sync_item(session, item)]
        except ItemNeedsLogin as exc:
            await session.rollback()
            await mark_needs_login(session, item_id)
            raise HTTPException(
                status_code=409,
                detail=f"{bank} needs you to sign in again ({exc.code})",
            ) from exc
    return await sync_user(session, request.state.user)


@router.post("/webhook")
async def plaid_webhook(request: Request, later: BackgroundTasks) -> dict:
    """Receive Plaid webhooks. Open to the internet, so nothing is read from
    one until its signature checks out. Plaid gives up after 10 seconds and
    sends it again, so the work is done after answering."""
    raw = await request.body()
    try:
        await asyncio.to_thread(
            plaid_webhook_check.verify, request.headers.get("plaid-verification"), raw
        )
    except jwt.PyJWTError as exc:
        log.warning("rejected webhook: %s", exc)
        raise HTTPException(status_code=401, detail="Unauthorized") from exc
    later.add_task(receive, json.loads(raw))
    return {"status": "received"}


# One bank at a time: Plaid can send several for it at once.
_busy: dict[str, asyncio.Lock] = {}


async def receive(body: dict) -> dict:
    """Act on a webhook as the owner of the Item it names."""
    item_id = body.get("item_id")
    log.info(
        "webhook type=%s code=%s item=%s", body.get("webhook_type"), body.get("webhook_code"), item_id
    )
    if not item_id:
        return {"status": "ignored"}
    async with SessionLocal() as session:
        with tenancy.as_system():
            owner_id = await session.scalar(select(Item.user_id).where(Item.item_id == item_id))
            owner = await session.get(User, owner_id) if owner_id is not None else None
        if owner is None:
            log.warning("webhook for unknown item=%s", item_id)
            return {"status": "unknown_item"}
        await users.unlock(session, owner)
        async with _busy.setdefault(item_id, asyncio.Lock()):
            with tenancy.as_user(owner.id):
                done = await _handle_webhook(session, owner, body, item_id)
                await session.commit()
    return done


async def _handle_webhook(
    session: AsyncSession, owner: User, body: dict, item_id: str
) -> dict:
    webhook_type = body.get("webhook_type")
    webhook_code = body.get("webhook_code")
    item = await session.get(Item, item_id)

    if webhook_type == "TRANSACTIONS" and webhook_code == "SYNC_UPDATES_AVAILABLE":
        try:
            result = await sync_item(session, item)
        except ItemNeedsLogin:
            await session.rollback()
            await mark_needs_login(session, item_id)
            return {"status": "login_required"}
        await alert_safely(session, owner)
        return {"status": "synced", "result": result.model_dump()}

    # Item needs re-auth — flag it so the UI can offer Link update mode.
    error_code = (body.get("error") or {}).get("error_code")
    if webhook_type == "ITEM" and (
        error_code in NEEDS_LOGIN
        or webhook_code in ("PENDING_EXPIRATION", "PENDING_DISCONNECT")
    ):
        item.status = "login_required"
        await session.flush()
        return {"status": "login_required"}

    return {"status": "ok"}
