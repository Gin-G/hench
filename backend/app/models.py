"""SQLAlchemy ORM models.

Plaid identifiers are used as natural primary keys where stable
(``item_id``, ``account_id``, ``transaction_id``) so syncs are idempotent.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import json

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from . import keys, tenancy
from .db import Base

# Money is stored as NUMERIC and therefore comes back as Decimal, never float.
Money = Numeric(14, 2)
# Rates are percentages, e.g. 24.99 for 24.99% APR.
Rate = Numeric(7, 4)


class Encrypted(TypeDecorator):
    """Text encrypted with its owner's data key (see keys.py).

    Written for the user in scope; read back with whichever user's key it
    names. SQL cannot compare or search these, so filtering on them happens
    in Python after the rows are loaded.
    """

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else keys.encrypt(str(value))

    def process_result_value(self, value, dialect):
        return None if value is None else keys.decrypt(value)


class EncryptedJSON(TypeDecorator):
    """A JSON document, encrypted as for ``Encrypted``."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else keys.encrypt(json.dumps(value, default=str))

    def process_result_value(self, value, dialect):
        return None if value is None else json.loads(keys.decrypt(value))


class User(Base):
    """Someone who signs in, by their Cloudflare Access (Google) email.

    Created on first sign-in. Everything else belongs to exactly one user,
    and each user's identifying text is encrypted with their own key: the
    random data key wrapped here by OpenBao (``key_provider`` "openbao") or,
    in local dev, by FERNET_KEY ("local").
    """

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    wrapped_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    key_provider: Mapped[str | None] = mapped_column(String, nullable=True)
    # Budget alerts are pushed to this ntfy topic: random, so the name itself
    # is what keeps it to the phone subscribed to it. Made on first use.
    ntfy_topic: Mapped[str | None] = mapped_column(String, nullable=True)
    alerts_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Owned:
    """Belongs to one user. Every query on it is filtered to the user in
    scope, and new rows default to that user (see tenancy.py)."""

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
        default=tenancy.current_user_id,
    )


class Item(Owned, Base):
    """A Plaid Item = one set of credentials at one institution."""

    __tablename__ = "items"

    # Plaid's item_id is the natural key.
    item_id: Mapped[str] = mapped_column(String, primary_key=True)
    institution_id: Mapped[str | None] = mapped_column(String, nullable=True)
    institution_name: Mapped[str | None] = mapped_column(String, nullable=True)
    # Plaid access token, encrypted with the owner's key.
    access_token: Mapped[str] = mapped_column(Encrypted, nullable=False)
    # /transactions/sync cursor; null until first sync completes.
    transactions_cursor: Mapped[str | None] = mapped_column(Text, nullable=True)
    # "active" | "login_required" — drives Link update-mode re-auth.
    status: Mapped[str] = mapped_column(String, default="active", nullable=False)
    last_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    accounts: Mapped[list["Account"]] = relationship(
        back_populates="item", cascade="all, delete-orphan"
    )


class Account(Owned, Base):
    __tablename__ = "accounts"

    account_id: Mapped[str] = mapped_column(String, primary_key=True)
    item_id: Mapped[str] = mapped_column(
        ForeignKey("items.item_id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str | None] = mapped_column(Encrypted, nullable=True)
    official_name: Mapped[str | None] = mapped_column(Encrypted, nullable=True)
    mask: Mapped[str | None] = mapped_column(Encrypted, nullable=True)
    type: Mapped[str | None] = mapped_column(String, nullable=True)
    subtype: Mapped[str | None] = mapped_column(String, nullable=True)
    # Set from the UI. Institutions often name every card identically (Chase
    # sends "CREDIT CARD" for all of them), so this wins over name when shown.
    # Sync never writes it.
    nickname: Mapped[str | None] = mapped_column(Encrypted, nullable=True)
    # Credit and loan accounts: the bank account their payment is drawn from,
    # set from the UI. Null means checking. Sync never writes it.
    pay_from_account_id: Mapped[str | None] = mapped_column(
        ForeignKey("accounts.account_id", ondelete="SET NULL"), nullable=True
    )
    # False leaves the account out of the forward-looking plan — its balance,
    # money landing in it, payments drawn from it, and for a card its debt —
    # while it stays linked and in cash flow. Set from the UI; sync never
    # writes it. For a spouse's own account, say.
    in_plan: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Bank accounts other than checking: an amount moved in from checking on
    # every payday, on top of what the bills drawn from the account need. It
    # builds up as a reserve those bills may not use: reserved_base, plus one
    # amount per paycheck landed after reserved_since (services.ledger).
    # Set from the UI; sync never writes them.
    save_per_paycheck: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    reserved_base: Mapped[Decimal] = mapped_column(
        Money, default=Decimal("0"), server_default="0", nullable=False
    )
    reserved_since: Mapped[date | None] = mapped_column(Date, nullable=True)
    # From this payday on, payroll sends save_per_paycheck straight here, so
    # it never passes through checking. Null: it is moved over by hand.
    save_deposit_since: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Credit and loan accounts: the APR to use in place of Plaid's, for a loan
    # Plaid reports no rate for, or a card whose rate it has wrong.
    apr_override: Mapped[Decimal | None] = mapped_column(Rate, nullable=True)
    # Credit and loan accounts: a fixed amount the bank pays each month by
    # autopay. It stands in for the minimum (whichever is larger) on the
    # timeline and in promo payoff maths. Set from the UI; sync never writes it.
    autopay_amount: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    # Credit accounts: autopay is set to the full statement balance (Chase's
    # "interest saving balance"), whatever that comes to; autopay_amount is
    # then ignored. Set from the UI; sync never writes it.
    autopay_full: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    # Credit and loan accounts: leave this card's own payment off the
    # timeline, because a detected payment from checking already stands for
    # it. Its balance is still tracked. Set from the UI; sync never writes it.
    payment_hidden: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # --- Promotional rate, entered by hand ---------------------------------
    # Plaid reports APRs but not when a promo ends. While promo_ends_on has
    # not passed, promo_apr applies to promo_balance (null = the whole
    # balance). Deferred interest means the interest waived so far is charged
    # back if the promo balance is not cleared by the end date.
    promo_apr: Mapped[Decimal | None] = mapped_column(Rate, nullable=True)
    promo_ends_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    promo_balance: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    promo_deferred_interest: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )

    # --- Balances, refreshed from /accounts/balance/get on each sync --------
    # Plaid's sign convention differs by account type: for depository accounts
    # `current` is what you have, for credit accounts it is what you *owe*
    # (positive = outstanding debt). `available` is null on many credit cards.
    current_balance: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    available_balance: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    # Credit accounts only; null for depository.
    credit_limit: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    iso_currency_code: Mapped[str | None] = mapped_column(String, nullable=True)
    balances_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    item: Mapped[Item] = relationship(back_populates="accounts")
    liability: Mapped["Liability | None"] = relationship(
        back_populates="account", cascade="all, delete-orphan", uselist=False
    )


class Transaction(Owned, Base):
    __tablename__ = "transactions"

    # Plaid transaction_id is the natural key — idempotent upserts.
    transaction_id: Mapped[str] = mapped_column(String, primary_key=True)
    account_id: Mapped[str] = mapped_column(
        ForeignKey("accounts.account_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    item_id: Mapped[str] = mapped_column(
        ForeignKey("items.item_id", ondelete="CASCADE"), index=True, nullable=False
    )
    # Plaid convention: positive = money out of the account (spending),
    # negative = money in (income/deposits).
    amount: Mapped[Decimal] = mapped_column(Money, nullable=False)
    iso_currency_code: Mapped[str | None] = mapped_column(String, nullable=True)
    date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    authorized_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    name: Mapped[str | None] = mapped_column(Encrypted, nullable=True)
    merchant_name: Mapped[str | None] = mapped_column(Encrypted, nullable=True)
    pending: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # On a posted transaction, the pending one it replaces (which Plaid
    # removes), so the same charge is not alerted on twice.
    pending_transaction_id: Mapped[str | None] = mapped_column(String, nullable=True)
    payment_channel: Mapped[str | None] = mapped_column(String, nullable=True)

    # Plaid Personal Finance Category, as delivered by Plaid (may be
    # superseded by a rule on sync — see category_primary/detailed below).
    pfc_primary: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    pfc_detailed: Mapped[str | None] = mapped_column(String, nullable=True)
    pfc_confidence: Mapped[str | None] = mapped_column(String, nullable=True)

    # Effective category after rule application at sync time. Falls back to
    # the PFC values. A category_override (if present) wins over these at
    # query time.
    category_primary: Mapped[str | None] = mapped_column(
        String, index=True, nullable=True
    )
    category_detailed: Mapped[str | None] = mapped_column(String, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    override: Mapped["CategoryOverride | None"] = relationship(
        back_populates="transaction",
        cascade="all, delete-orphan",
        uselist=False,
    )


class CategoryOverride(Owned, Base):
    """A manual, per-transaction category correction from the UI."""

    __tablename__ = "category_overrides"

    transaction_id: Mapped[str] = mapped_column(
        ForeignKey("transactions.transaction_id", ondelete="CASCADE"),
        primary_key=True,
    )
    category_primary: Mapped[str] = mapped_column(String, nullable=False)
    category_detailed: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    transaction: Mapped[Transaction] = relationship(back_populates="override")


class Liability(Owned, Base):
    """Credit card / student loan / mortgage detail from /liabilities/get.

    One row per account that Plaid reports a liability for, so this is keyed on
    ``account_id`` rather than carrying its own id. Plaid returns three
    differently-shaped payloads (credit, student, mortgage); rather than three
    tables this is their union with a ``liability_type``
    discriminator, and everything unmodelled is kept in ``raw`` so a forecast
    can reach for it later without another migration.

    This is what makes "pay more than the minimum" answerable: APR, minimum
    payment, statement balance and due date all arrive here.
    """

    __tablename__ = "liabilities"

    account_id: Mapped[str] = mapped_column(
        ForeignKey("accounts.account_id", ondelete="CASCADE"), primary_key=True
    )
    # "credit" | "student" | "mortgage"
    liability_type: Mapped[str] = mapped_column(String, nullable=False)

    # --- Common across all three types -------------------------------------
    next_payment_due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    minimum_payment_amount: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    last_payment_amount: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    last_payment_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_overdue: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    # --- Credit cards ------------------------------------------------------
    last_statement_balance: Mapped[Decimal | None] = mapped_column(
        Money, nullable=True
    )
    last_statement_issue_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Plaid returns a list of APRs per card (purchase, cash advance, balance
    # transfer, special). The full list lives in `aprs`; this is the purchase
    # APR pulled out, since that is the one payoff maths wants.
    purchase_apr: Mapped[Decimal | None] = mapped_column(Rate, nullable=True)
    aprs: Mapped[list | None] = mapped_column(JSONB, nullable=True)

    # --- Student loans and mortgages ---------------------------------------
    interest_rate_percentage: Mapped[Decimal | None] = mapped_column(
        Rate, nullable=True
    )
    origination_principal_amount: Mapped[Decimal | None] = mapped_column(
        Money, nullable=True
    )
    origination_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    outstanding_interest_amount: Mapped[Decimal | None] = mapped_column(
        Money, nullable=True
    )
    expected_payoff_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    loan_status: Mapped[str | None] = mapped_column(String, nullable=True)

    raw: Mapped[dict | None] = mapped_column(EncryptedJSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    account: Mapped[Account] = relationship(back_populates="liability")


class RecurringStream(Owned, Base):
    """A detected recurring inflow or outflow from /transactions/recurring/get.

    Inflow streams are where paydays come from; outflow streams are bills and
    subscriptions that never appear in /liabilities/get because they are not
    debt. Plaid needs roughly 90 days of history and at least two occurrences
    before it will detect a stream, so this table stays empty for a while
    after linking.
    """

    __tablename__ = "recurring_streams"

    stream_id: Mapped[str] = mapped_column(String, primary_key=True)
    account_id: Mapped[str] = mapped_column(
        ForeignKey("accounts.account_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    item_id: Mapped[str] = mapped_column(
        ForeignKey("items.item_id", ondelete="CASCADE"), index=True, nullable=False
    )
    # "inflow" (income) | "outflow" (bills, subscriptions)
    direction: Mapped[str] = mapped_column(String, index=True, nullable=False)

    description: Mapped[str | None] = mapped_column(Encrypted, nullable=True)
    merchant_name: Mapped[str | None] = mapped_column(Encrypted, nullable=True)

    # WEEKLY | BIWEEKLY | SEMI_MONTHLY | MONTHLY | ANNUALLY | UNKNOWN
    frequency: Mapped[str | None] = mapped_column(String, nullable=True)
    # Plaid amounts here follow the transaction convention: positive = money
    # out. Inflow streams therefore arrive negative.
    average_amount: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    last_amount: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    iso_currency_code: Mapped[str | None] = mapped_column(String, nullable=True)

    first_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    predicted_next_date: Mapped[date | None] = mapped_column(
        Date, index=True, nullable=True
    )

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # MATURE | EARLY_DETECTION | TOMBSTONED | UNKNOWN
    status: Mapped[str | None] = mapped_column(String, nullable=True)

    category_primary: Mapped[str | None] = mapped_column(String, nullable=True)
    category_detailed: Mapped[str | None] = mapped_column(String, nullable=True)

    # Set from the UI to drop a stream from the upcoming timeline — interest
    # charges, one-off purchases Plaid mistook for a pattern, and the like.
    # Sync never writes it, so a hidden stream stays hidden.
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # The transactions Plaid built the stream from, to tell when it is a
    # linked card's own payment seen from the paying side.
    transaction_ids: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # Set from the UI: both this and the card it looks like are real, so
    # stop flagging them as a duplicate.
    not_duplicate: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Set from the UI: "debt" (a payment that ends once something is paid
    # off), "essential" (a cost that stays) or "optional". Null guesses from
    # the category. Sync never writes it.
    commitment: Mapped[str | None] = mapped_column(String, nullable=True)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Bill(Owned, Base):
    """A bill entered by hand, for everything Plaid cannot see.

    Rent paid by check, a utility on an unlinked card, a car loan at a lender
    that is not linked: none of these reach /liabilities/get or
    /transactions/recurring/get, so they are recorded here instead. Setting
    ``balance`` (and optionally ``apr``) makes the bill a debt as well, and it
    then appears alongside the Plaid liabilities in ``GET /debts``.

    Only ``next_due_date`` is stored; later occurrences are projected from
    ``frequency``. ``due_day`` pins the day of month so a bill due on the 31st
    comes back to the 31st after a short month instead of drifting to the 28th.
    """

    __tablename__ = "bills"
    # One bill per fetcher per user.
    __table_args__ = (UniqueConstraint("user_id", "source"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Encrypted, nullable=False)
    # Expected payment. Null for a bill whose amount is not known in advance.
    amount: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    # once | weekly | biweekly | monthly | quarterly | annually
    frequency: Mapped[str] = mapped_column(String, default="monthly", nullable=False)
    next_due_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    due_day: Mapped[int] = mapped_column(Integer, nullable=False)
    autopay: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    category: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(Encrypted, nullable=True)
    # The account it is paid from: a bank account, or a credit card when the
    # bill is charged to one. Null means checking.
    pay_from_account_id: Mapped[str | None] = mapped_column(
        ForeignKey("accounts.account_id", ondelete="SET NULL"), nullable=True
    )

    # --- Debt, when the bill is paying something down ----------------------
    # Outstanding balance, positive = owed. Edited by hand; marking a payment
    # does not reduce it, because how much of a payment is principal depends on
    # interest the app does not know the lender charged.
    balance: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    apr: Mapped[Decimal | None] = mapped_column(Rate, nullable=True)
    # Promotional rate, as on Account.
    promo_apr: Mapped[Decimal | None] = mapped_column(Rate, nullable=True)
    promo_ends_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    promo_balance: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    promo_deferred_interest: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )

    last_paid_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # True when next_due_date is a guess — the source did not state one, so it
    # was projected from when past bills were paid. Shown as "est." in the UI.
    due_date_estimated: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )

    # --- Kept up to date by sync rather than by hand -----------------------
    # Null for a bill entered by hand. Otherwise the fetcher that owns it
    # ("longmont"), which overwrites amount and due date on each run.
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    source_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Every attempt, successful or not — what the fetch rate limit keys on.
    source_attempted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Why the last attempt failed; cleared on success. The bill keeps its last
    # good figures meanwhile.
    source_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # What the fetcher read, for display and for debugging a parse.
    source_detail: Mapped[dict | None] = mapped_column(EncryptedJSON, nullable=True)

    # Cleared when a one-off bill is paid, or by hand to stop a bill without
    # losing its history.
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class PlannedPayment(Owned, Base):
    """An amount the user chose for one card or loan payment, by its due date.

    Each payment is its own: setting next month's leaves this month's alone.
    A payment with none planned goes at the last amount paid (see
    services.bills). A planning figure only: whether a payment was made is
    still read from the synced transactions. Exactly one of account_id (a
    card or loan's own payment) and stream_id (a loan payment Plaid sees only
    from checking) is set. Set from the UI; sync never writes it.
    """

    __tablename__ = "planned_payments"
    __table_args__ = (
        UniqueConstraint("account_id", "due_date"),
        UniqueConstraint("stream_id", "due_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str | None] = mapped_column(
        ForeignKey("accounts.account_id", ondelete="CASCADE"), index=True, nullable=True
    )
    stream_id: Mapped[str | None] = mapped_column(
        ForeignKey("recurring_streams.stream_id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Money, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Holding(Owned, Base):
    """Something owned or owed that is not linked: the home, the car, a
    retirement account, the mortgage, a loan at a lender Plaid cannot reach.

    ``value`` is the latest figure, positive either way: what an asset is
    worth, what a debt has left to pay. Every figure entered is also kept in
    holding_values with its date, for the net worth history.
    """

    __tablename__ = "holdings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Encrypted, nullable=False)
    # "asset" | "debt"
    kind: Mapped[str] = mapped_column(String, nullable=False)
    # home | vehicle | retirement | investment | cash | other (assets);
    # mortgage | auto_loan | student_loan | personal_loan | other (debts)
    category: Mapped[str] = mapped_column(String, nullable=False)
    value: Mapped[Decimal] = mapped_column(Money, nullable=False)
    as_of: Mapped[date] = mapped_column(Date, nullable=False)
    # A debt: the asset it is secured on, the mortgage's home, so the
    # equity in it can be shown.
    secured_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("holdings.id", ondelete="SET NULL"), nullable=True
    )
    # A debt: its yearly rate, and the detected payment that pays it.
    apr: Mapped[Decimal | None] = mapped_column(Rate, nullable=True)
    stream_id: Mapped[str | None] = mapped_column(
        ForeignKey("recurring_streams.stream_id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[str | None] = mapped_column(Encrypted, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    values: Mapped[list["HoldingValue"]] = relationship(
        back_populates="holding",
        cascade="all, delete-orphan",
        order_by="HoldingValue.as_of",
    )


class HoldingValue(Owned, Base):
    """One dated figure for a holding; the latest on or before a date is
    what it was worth then."""

    __tablename__ = "holding_values"
    __table_args__ = (UniqueConstraint("holding_id", "as_of"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    holding_id: Mapped[int] = mapped_column(
        ForeignKey("holdings.id", ondelete="CASCADE"), index=True, nullable=False
    )
    as_of: Mapped[date] = mapped_column(Date, nullable=False)
    value: Mapped[Decimal] = mapped_column(Money, nullable=False)

    holding: Mapped[Holding] = relationship(back_populates="values")


class OAuthToken(Owned, Base):
    """A long-lived grant from a third party, e.g. read-only Gmail.

    One row per provider per user. The refresh token, and whose mailbox it
    reads, are encrypted with that user's key.
    """

    __tablename__ = "oauth_tokens"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
        default=tenancy.current_user_id,
    )
    provider: Mapped[str] = mapped_column(String, primary_key=True)
    # Whose account the grant is for, shown in the UI.
    account_email: Mapped[str | None] = mapped_column(Encrypted, nullable=True)
    scope: Mapped[str] = mapped_column(String, nullable=False)
    refresh_token: Mapped[str] = mapped_column(Encrypted, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Rule(Owned, Base):
    """Merchant-pattern -> category mapping, applied during sync and, when the
    rules change, to everything already here (services.rules.recategorize).

    ``match_type`` is "contains" (case-insensitive substring) or "regex".
    Matched against merchant_name, falling back to the transaction name.
    Lowest ``priority`` number wins when multiple rules match.
    """

    __tablename__ = "rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Encrypted like the names it is matched against: it says where they shop.
    pattern: Mapped[str] = mapped_column(Encrypted, nullable=False)
    match_type: Mapped[str] = mapped_column(String, default="contains", nullable=False)
    category_primary: Mapped[str] = mapped_column(String, nullable=False)
    category_detailed: Mapped[str | None] = mapped_column(String, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Budget(Owned, Base):
    """A monthly limit on one spending group ("Shopping") or one item in it
    ("Costco, Target & Walmart"), as the cash-flow chart names them."""

    __tablename__ = "budgets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group: Mapped[str] = mapped_column(String, nullable=False)
    # None = the whole group.
    item: Mapped[str | None] = mapped_column(String, nullable=True)
    amount: Mapped[Decimal] = mapped_column(Money, nullable=False)
    # The highest percent level alerted on (services/budgets.LEVELS), and the
    # month it was in, by its first day; another month starts again from 0.
    alerted_month: Mapped[date | None] = mapped_column(Date, nullable=True)
    alerted_pct: Mapped[int] = mapped_column(Integer, server_default="0", default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # One budget per group or item; NULLS NOT DISTINCT so a group's own
    # (item None) counts too.
    __table_args__ = (
        UniqueConstraint(
            "user_id", "group", "item", postgresql_nulls_not_distinct=True
        ),
    )


tenancy.install(Owned)
