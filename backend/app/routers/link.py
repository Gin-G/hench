"""Plaid Link: token creation (incl. update mode), public_token exchange."""
from __future__ import annotations

import logging

import plaid
from fastapi import APIRouter, Depends, HTTPException, Request
from plaid.model.country_code import CountryCode
from plaid.model.institutions_get_by_id_request import InstitutionsGetByIdRequest
from plaid.model.item_get_request import ItemGetRequest
from plaid.model.item_remove_request import ItemRemoveRequest
from plaid.model.link_token_create_request_update import LinkTokenCreateRequestUpdate
from plaid.model.item_public_token_exchange_request import (
    ItemPublicTokenExchangeRequest,
)
from plaid.model.link_token_create_request import LinkTokenCreateRequest
from plaid.model.link_token_create_request_user import LinkTokenCreateRequestUser
from plaid.model.products import Products
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..crypto import legacy
from ..db import get_session
from ..models import Account, Item, Transaction
from ..plaid_client import get_plaid_client
from ..schemas import (
    CreateLinkTokenRequest,
    CreateLinkTokenResponse,
    ExchangePublicTokenRequest,
    ExchangePublicTokenResponse,
    ItemContents,
)
from ..services.bills import account_label
from ..services.enrich import _plaid_error_code
from ..services.relink import merge_items, same_bank_items
from ..services.sync import sync_item

log = logging.getLogger("hench.link")
router = APIRouter(prefix="/link", tags=["link"])


def _require_plaid_creds() -> None:
    settings = get_settings()
    if not settings.plaid_client_id or not settings.plaid_secret:
        raise HTTPException(
            status_code=400,
            detail=(
                "Plaid credentials are not configured. Set PLAID_CLIENT_ID and "
                "PLAID_SECRET (copy .env.example to .env, then restart)."
            ),
        )


@router.post("/create_link_token", response_model=CreateLinkTokenResponse)
async def create_link_token(
    body: CreateLinkTokenRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> CreateLinkTokenResponse:
    _require_plaid_creds()
    settings = get_settings()
    client = get_plaid_client()

    kwargs = dict(
        user=LinkTokenCreateRequestUser(client_user_id=f"hench-user-{request.state.user.id}"),
        client_name=settings.link_name,
        country_codes=[CountryCode(c) for c in settings.plaid_country_codes],
        language="en",
    )
    if settings.plaid_webhook_url:
        kwargs["webhook"] = settings.plaid_webhook_url
    if settings.plaid_redirect_uri:
        kwargs["redirect_uri"] = settings.plaid_redirect_uri

    if body.item_id:
        # Update mode (ITEM_LOGIN_REQUIRED re-auth): pass the access_token and
        # omit products — Plaid re-opens Link for the existing Item.
        item = await session.get(Item, body.item_id)
        if item is None:
            raise HTTPException(status_code=404, detail="unknown item_id")
        kwargs["access_token"] = legacy(item.access_token)
        # Let the user add accounts at the bank they did not share before.
        kwargs["update"] = LinkTokenCreateRequestUpdate(account_selection_enabled=True)
    else:
        kwargs["products"] = [Products(p) for p in settings.plaid_products]
        # Only valid on an initial link — update mode rejects it.
        if settings.plaid_additional_consented_products:
            kwargs["additional_consented_products"] = [
                Products(p) for p in settings.plaid_additional_consented_products
            ]

    request = LinkTokenCreateRequest(**kwargs)
    resp = client.link_token_create(request)
    return CreateLinkTokenResponse(
        link_token=resp.link_token,
        expiration=str(resp.expiration) if getattr(resp, "expiration", None) else None,
    )


@router.post("/exchange", response_model=ExchangePublicTokenResponse)
async def exchange_public_token(
    body: ExchangePublicTokenRequest,
    session: AsyncSession = Depends(get_session),
) -> ExchangePublicTokenResponse:
    _require_plaid_creds()
    client = get_plaid_client()
    settings = get_settings()

    exchange = client.item_public_token_exchange(
        ItemPublicTokenExchangeRequest(public_token=body.public_token)
    )
    access_token = exchange.access_token
    item_id = exchange.item_id

    # Best-effort institution metadata.
    institution_id = None
    institution_name = None
    try:
        item_resp = client.item_get(ItemGetRequest(access_token=access_token))
        institution_id = item_resp.item.institution_id
        if institution_id:
            inst = client.institutions_get_by_id(
                InstitutionsGetByIdRequest(
                    institution_id=institution_id,
                    country_codes=[
                        CountryCode(c) for c in settings.plaid_country_codes
                    ],
                )
            )
            institution_name = inst.institution.name
    except Exception:  # noqa: BLE001 - metadata is non-critical
        log.warning("could not fetch institution metadata for item=%s", item_id)

    item = await session.get(Item, item_id)
    if item is None:
        # Encrypted with the signed-in user's key as it is written.
        item = Item(item_id=item_id, access_token=access_token)
        session.add(item)
    else:
        # Re-link / update-mode completion: refresh the stored token.
        item.access_token = access_token
    item.institution_id = institution_id
    item.institution_name = institution_name
    item.status = "active"
    await session.flush()

    # Kick off an initial sync so the dashboard has data immediately.
    try:
        await sync_item(session, item)
        synced = True
    except Exception:  # noqa: BLE001
        log.exception("initial sync failed for item=%s", item_id)
        synced = False

    # The same bank linked again from scratch, rather than repaired in update
    # mode: fold the old connection into this one, or every account there
    # would count twice. Only once the new one has its transactions, so the
    # merge can tell which old ones it already carries.
    removed_tokens = []
    if synced:
        for old in await same_bank_items(session, item):
            old_id, old_token = old.item_id, legacy(old.access_token)
            report = await merge_items(session, old_id, item_id, keep_unmatched=True)
            log.info("re-link of the same bank: %s", report)
            removed_tokens.append((old_id, old_token))
        await session.commit()
    for old_id, token in removed_tokens:
        try:
            client.item_remove(ItemRemoveRequest(access_token=token))
        except Exception:  # noqa: BLE001 - often already dead at the bank
            log.warning("could not remove old item=%s at Plaid", old_id)

    return ExchangePublicTokenResponse(
        item_id=item_id, institution_name=institution_name
    )


async def _item(session: AsyncSession, item_id: str) -> Item:
    item = await session.get(Item, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Bank not found")
    return item


@router.get("/{item_id}", response_model=ItemContents)
async def item_contents(
    item_id: str, session: AsyncSession = Depends(get_session)
) -> ItemContents:
    """What removing a bank would delete, to ask about first."""
    item = await _item(session, item_id)
    accounts = (await session.scalars(select(Account).where(Account.item_id == item_id))).all()
    count, since = (
        await session.execute(
            select(func.count(), func.min(Transaction.date)).where(Transaction.item_id == item_id)
        )
    ).one()
    return ItemContents(
        institution_name=item.institution_name,
        accounts=[account_label(a) for a in accounts],
        transactions=count,
        since=since,
    )


# Plaid no longer knows the connection, so there is nothing left to end there.
_GONE = {"ITEM_NOT_FOUND", "INVALID_ACCESS_TOKEN"}


@router.delete("/{item_id}", status_code=204)
async def unlink(item_id: str, session: AsyncSession = Depends(get_session)) -> None:
    """End the connection at Plaid, and delete the bank's accounts and their
    transactions here. If Plaid refuses, nothing is deleted: a connection
    forgotten here but live there could not be ended later."""
    item = await _item(session, item_id)
    token = legacy(item.access_token)
    session.expunge_all()
    await session.execute(delete(Item).where(Item.item_id == item_id))
    try:
        get_plaid_client().item_remove(ItemRemoveRequest(access_token=token))
    except plaid.ApiException as exc:
        if _plaid_error_code(exc) not in _GONE:
            raise  # rolls the delete back
        log.info("item=%s was already gone at Plaid", item_id)
    log.info("removed item=%s", item_id)
