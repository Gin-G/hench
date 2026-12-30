"""Pydantic request/response models for the frontend API."""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


# --- Link ------------------------------------------------------------------
class CreateLinkTokenRequest(BaseModel):
    # When set, a link token for *update mode* (re-auth) is created for the
    # given Item instead of a brand-new link.
    item_id: str | None = None


class CreateLinkTokenResponse(BaseModel):
    link_token: str
    expiration: str | None = None


class ExchangePublicTokenRequest(BaseModel):
    public_token: str


class ExchangePublicTokenResponse(BaseModel):
    item_id: str
    institution_name: str | None = None


# --- Items -----------------------------------------------------------------
class ItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    item_id: str
    institution_name: str | None
    status: str
    last_synced_at: datetime | None


class ItemContents(BaseModel):
    """What goes with a bank when it is removed."""

    institution_name: str | None
    accounts: list[str]
    transactions: int
    since: date | None


# --- Accounts, balances, liabilities ---------------------------------------
# Money on these stays Decimal rather than float, because these feed payoff and
# allocation maths rather than a chart. Pydantic v2 serialises Decimal to a
# JSON *string* ("41.00", not 41.0), which avoids a binary-float round trip
# entirely — but means the frontend must parse rather than assume a number.
# The older TransactionOut/SankeyResponse fields stay float deliberately, so
# nothing currently rendering a chart changes shape.
class LiabilityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    liability_type: str
    next_payment_due_date: date | None = None
    minimum_payment_amount: Decimal | None = None
    last_payment_amount: Decimal | None = None
    last_payment_date: date | None = None
    is_overdue: bool | None = None
    last_statement_balance: Decimal | None = None
    last_statement_issue_date: date | None = None
    purchase_apr: Decimal | None = None
    interest_rate_percentage: Decimal | None = None
    origination_principal_amount: Decimal | None = None
    expected_payoff_date: date | None = None
    loan_status: str | None = None


class AccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    account_id: str
    item_id: str
    name: str | None = None
    nickname: str | None = None
    in_plan: bool = True
    official_name: str | None = None
    mask: str | None = None
    type: str | None = None
    subtype: str | None = None
    current_balance: Decimal | None = None
    available_balance: Decimal | None = None
    credit_limit: Decimal | None = None
    iso_currency_code: str | None = None
    balances_updated_at: datetime | None = None
    institution_name: str | None = None
    pay_from_account_id: str | None = None
    apr_override: Decimal | None = None
    autopay_amount: Decimal | None = None
    autopay_full: bool = False
    payment_hidden: bool = False
    promo_apr: Decimal | None = None
    promo_ends_on: date | None = None
    promo_balance: Decimal | None = None
    promo_deferred_interest: bool = False
    liability: LiabilityOut | None = None


class RecurringStreamOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    stream_id: str
    account_id: str
    direction: str
    description: str | None = None
    merchant_name: str | None = None
    frequency: str | None = None
    average_amount: Decimal | None = None
    last_amount: Decimal | None = None
    first_date: date | None = None
    last_date: date | None = None
    predicted_next_date: date | None = None
    is_active: bool
    hidden: bool
    not_duplicate: bool = False
    commitment: str | None = None
    status: str | None = None
    category_primary: str | None = None
    category_detailed: str | None = None


class AccountUpdate(BaseModel):
    """Partial update: only the fields sent are changed."""

    # Blank or null clears the nickname back to the institution's name.
    nickname: str | None = None
    # False leaves the account out of the plan (see models.Account.in_plan).
    in_plan: bool | None = None
    # Bank accounts other than checking: moved in from checking each payday on
    # top of its bills. Null or 0 stops adding; what is reserved stays so.
    save_per_paycheck: Decimal | None = Field(default=None, ge=0)
    # The first payday payroll sends that amount straight there. Null: it is
    # moved from checking by hand.
    save_deposit_since: date | None = None
    # What is set aside there so far, corrected by hand (after spending it, say).
    reserved: Decimal | None = Field(default=None, ge=0)
    # Credit and loan accounts only: the bank account that pays them. Null
    # goes back to checking.
    pay_from_account_id: str | None = None
    # Credit and loan accounts only. Null clears each.
    apr_override: Decimal | None = Field(default=None, ge=0, le=100)
    # Fixed monthly autopay; null means the bank pays the minimum.
    autopay_amount: Decimal | None = Field(default=None, gt=0)
    # Cards only: autopay pays the whole statement, instead of an amount.
    autopay_full: bool | None = None
    # Leave the card's own payment off the timeline, a detected payment from
    # checking standing for it instead.
    payment_hidden: bool | None = None
    promo_apr: Decimal | None = Field(default=None, ge=0, le=100)
    promo_ends_on: date | None = None
    promo_balance: Decimal | None = Field(default=None, ge=0)
    promo_deferred_interest: bool | None = None


# A payment that ends once a debt is paid off, a cost that stays, or one
# that could go.
Commitment = Literal["debt", "essential", "optional"]


class PaymentPlanIn(BaseModel):
    """The amount chosen for one card or loan payment; null goes back to the
    usual one. Only that payment changes, not the months around it."""

    # "card" for a card or loan's own payment, "recurring" for a loan payment
    # detected from checking: the UpcomingPayment's source and ref_id.
    source: Literal["card", "recurring"]
    ref_id: str
    due_date: date
    amount: Decimal | None = Field(default=None, ge=0)


class RecurringStreamUpdate(BaseModel):
    """Partial update: only the fields sent are changed."""

    hidden: bool | None = None
    # True: this and the linked card it looks like are both real payments.
    not_duplicate: bool | None = None
    # Debt, essential or optional; null goes back to the guess from its
    # category.
    commitment: Commitment | None = None


# --- Bills and debts -------------------------------------------------------
# Money stays Decimal (a JSON string) here too, for the same reason as above.
BillFrequency = Literal["once", "weekly", "biweekly", "monthly", "quarterly", "annually"]


class BillIn(BaseModel):
    name: str = Field(min_length=1)
    amount: Decimal | None = Field(default=None, ge=0)
    frequency: BillFrequency = "monthly"
    next_due_date: date
    autopay: bool = False
    category: str | None = None
    notes: str | None = None
    pay_from_account_id: str | None = None
    balance: Decimal | None = Field(default=None, ge=0)
    apr: Decimal | None = Field(default=None, ge=0, le=100)
    promo_apr: Decimal | None = Field(default=None, ge=0, le=100)
    promo_ends_on: date | None = None
    promo_balance: Decimal | None = Field(default=None, ge=0)
    promo_deferred_interest: bool = False
    active: bool = True


class BillUpdate(BaseModel):
    """Partial update: only the fields sent are changed, and an explicit null
    clears an optional field (e.g. ``balance: null`` stops a bill being a debt).
    """

    name: str | None = Field(default=None, min_length=1)
    amount: Decimal | None = Field(default=None, ge=0)
    frequency: BillFrequency | None = None
    next_due_date: date | None = None
    autopay: bool | None = None
    category: str | None = None
    notes: str | None = None
    pay_from_account_id: str | None = None
    balance: Decimal | None = Field(default=None, ge=0)
    apr: Decimal | None = Field(default=None, ge=0, le=100)
    promo_apr: Decimal | None = Field(default=None, ge=0, le=100)
    promo_ends_on: date | None = None
    promo_balance: Decimal | None = Field(default=None, ge=0)
    promo_deferred_interest: bool | None = None
    active: bool | None = None


class BillOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    amount: Decimal | None
    frequency: str
    next_due_date: date
    autopay: bool
    category: str | None
    notes: str | None
    pay_from_account_id: str | None = None
    balance: Decimal | None
    apr: Decimal | None
    promo_apr: Decimal | None = None
    promo_ends_on: date | None = None
    promo_balance: Decimal | None = None
    promo_deferred_interest: bool = False
    last_paid_date: date | None
    active: bool
    due_date_estimated: bool = False
    # Set when sync owns this bill (e.g. "longmont"); edits would be overwritten.
    source: str | None = None
    source_synced_at: datetime | None = None
    source_error: str | None = None


class MarkPaidRequest(BaseModel):
    # Defaults to today.
    paid_on: date | None = None


class UpcomingPayment(BaseModel):
    """One dated payment on the timeline, whichever source it came from."""

    # bill = entered by hand; card = Plaid liability; recurring = a stream
    # Plaid detected from transaction history.
    source: Literal["bill", "card", "recurring"]
    # Bill id, account_id or stream_id, depending on source.
    ref_id: str
    name: str
    due_date: date
    amount: Decimal | None = None
    # "minimum" for card minimums, "autopay" for a card's fixed autopay,
    # "last" for the last amount paid, "planned" for an amount the user chose
    # for this one payment, "average" for a detected stream's typical amount;
    # null when it is the bill's own figure.
    amount_basis: Literal["minimum", "autopay", "statement", "last", "planned", "average"] | None = None
    # A card or loan payment whose amount can be set from its row.
    editable: bool = False
    statement_balance: Decimal | None = None
    autopay: bool | None = None
    overdue: bool = False
    # A card already paid this cycle — Plaid keeps showing the old due date
    # until the next statement closes. Known from payments posted to the card
    # since its statement (pending included) covering the minimum, or from the
    # bank's own last-payment date where it reports one.
    paid: bool = False
    # What has been paid toward this cycle so far, and when the latest payment
    # posted, as seen in the card's transactions. Set for cards only.
    paid_amount: Decimal | None = None
    paid_date: date | None = None
    account: str | None = None
    # The due date is projected, not stated by the biller.
    estimated: bool = False
    # "cash" leaves a bank account on the due date; "card" is charged to a
    # credit card and so is paid through that card's own payment.
    pay_from: Literal["cash", "card"] = "cash"
    # The account the money leaves: the stream's own account for a detected
    # payment, the user's choice for a bill or a card. Null means checking.
    pay_from_account_id: str | None = None
    pay_from_name: str | None = None
    # Set for a bill kept up to date by sync, e.g. "longmont".
    synced_from: str | None = None
    # Possibly the same payment as another row: a detected payment from
    # checking that matches a linked card's payments, flagged on both. The
    # other row's source, ref_id and name.
    duplicate_source: Literal["card", "recurring"] | None = None
    duplicate_ref_id: str | None = None
    duplicate_name: str | None = None
    # A detected payment kept in place of a card's own payment row: the card
    # it pays down.
    pays_account_id: str | None = None


class UpcomingResponse(BaseModel):
    start: date
    end: date
    payments: list[UpcomingPayment]
    # Sum of every unpaid payment with a known amount, overdue included, less
    # those charged to a card (counted in the card's own payment instead).
    total_due: Decimal


class DebtOut(BaseModel):
    source: Literal["plaid", "manual", "holding"]
    # account_id, the bill id for manual debts, "holding:" and the id for one
    # entered under what is owed.
    ref_id: str
    name: str
    institution: str | None = None
    # credit | student | mortgage | loan | other
    kind: str
    balance: Decimal
    credit_limit: Decimal | None = None
    # The rate an extra dollar paid today saves: the promo rate while a promo
    # covers the whole balance, the regular rate otherwise. What the list is
    # ranked by.
    apr: Decimal | None = None
    # The regular rate: the user's override, else Plaid's, else the bill's.
    base_apr: Decimal | None = None
    apr_overridden: bool = False
    promo_apr: Decimal | None = None
    promo_ends_on: date | None = None
    promo_balance: Decimal | None = None
    promo_deferred_interest: bool = False
    # The promo has not ended yet.
    promo_active: bool = False
    # Monthly payment that clears the promo balance by the end date, over
    # the payments due before it, and whether the planned payment (autopay,
    # else the minimum) alone does.
    promo_monthly_needed: Decimal | None = None
    promo_on_track: bool | None = None
    promo_payments_left: int | None = None
    # What the planned payment leaves of the promo balance at the end date,
    # with no new charges: the amount to make up on top of it.
    promo_left_at_end: Decimal | None = None
    autopay_amount: Decimal | None = None
    autopay_full: bool = False
    # Plaid's APR breakdown for a card, e.g. a 0% balance transfer on part of
    # the balance: a hint for filling in the promo.
    plaid_aprs: list[dict] = []
    minimum_payment: Decimal | None = None
    next_due_date: date | None = None
    statement_balance: Decimal | None = None
    is_overdue: bool = False
    # The detected payment that pays it, when that is where its payment is
    # known from.
    stream_id: str | None = None
    # Entered by hand: for editing, and to say how old the balance is.
    holding: "HoldingOut | None" = None


class UnknownDebt(BaseModel):
    """A loan seen being paid whose balance is not known."""

    stream_id: str
    name: str
    payment: Decimal | None = None
    next_due_date: date | None = None
    # A guess at the kind of holding, from the payment's category.
    category: str = "other"


class DebtsResponse(BaseModel):
    # Highest current rate first.
    debts: list[DebtOut]
    # Being paid, but left out of the total until a balance is entered.
    unknown: list[UnknownDebt] = []
    total_balance: Decimal
    total_minimum: Decimal
    # Where extra money should go now, and why.
    target: DebtOut | None = None
    target_reason: str | None = None


class CashAccount(BaseModel):
    account_id: str
    name: str
    available: Decimal


class Paycheck(BaseModel):
    name: str
    date: date
    amount: Decimal
    account: str | None = None
    account_id: str | None = None
    stream_id: str | None = None


class FundingAccount(BaseModel):
    """A bank account other than checking that pays some of the bills.

    Projected on its own: a mortgage drawn from savings is covered by
    savings, not checking. Money already sitting in it is not counted as
    spare for debt — only a shortfall carries over, as a transfer checking
    has to make.
    """

    account_id: str
    name: str
    available: Decimal
    due_total: Decimal
    due_count: int
    low_point: Decimal
    low_point_date: date


class PlanResponse(BaseModel):
    """Cash now, less what is due before the next paycheck."""

    as_of: date
    cash_accounts: list[CashAccount]
    cash_total: Decimal
    next_paycheck: Paycheck | None
    # Every projected paycheck over the next few weeks, for marking paydays.
    paychecks: list[Paycheck]
    # Recurring transfers into a bank account over the same weeks, from
    # another of the user's accounts or from outside (e.g. Venmo).
    transfers_in: list[Paycheck] = []
    # Payments due on or before this date are counted: the next payday, or a
    # fortnight out when no paycheck has been detected.
    until: date
    due_total: Decimal
    due_count: int
    # Payments in the window with no known amount, so not in due_total.
    unknown_amounts: int
    left_over: Decimal
    # Lowest projected checking balance between now and ``horizon``, walking
    # every bill and paycheck in date order.
    horizon: date
    low_point: Decimal
    low_point_date: date
    # The same walk over every bank account in the plan together (checking
    # and savings, say). Money moves freely between them, so this, not
    # checking alone, is how short the user really runs: negative means that
    # much has to come in from outside the plan by that date.
    cash_low_point: Decimal
    cash_low_point_date: date
    # The most that can go to debt today without a later bill coming up
    # short anywhere: the combined low point, floored at zero.
    safe_extra: Decimal
    # The day the balances behind safe_extra are at their lowest.
    safe_extra_date: date
    # Savings set aside (now, before what coming paydays add), which
    # safe_extra leaves alone.
    reserved: Decimal = Decimal("0")
    # Savings and other bank accounts that bills are drawn from, each
    # projected over the same lookahead. A negative low point there is money
    # to move over from checking before that date.
    funding_accounts: list[FundingAccount] = []
    # Where extra money does the most; see DebtsResponse.target.
    target_debt: DebtOut | None
    target_reason: str | None = None


# --- Sync ------------------------------------------------------------------
class SyncResult(BaseModel):
    item_id: str
    added: int = 0
    modified: int = 0
    removed: int = 0


# --- Transactions ----------------------------------------------------------
class TransactionOut(BaseModel):
    transaction_id: str
    account_id: str
    date: date
    amount: float
    name: str | None
    merchant_name: str | None
    pending: bool
    # Effective category (override > rule/PFC).
    category_primary: str | None
    category_detailed: str | None
    # The same as the chart and the budgets name it.
    category_label: str
    # Original Plaid category, surfaced so the UI can show what was overridden.
    pfc_primary: str | None
    pfc_detailed: str | None
    is_overridden: bool
    # Plaid itself was not sure of the category shown.
    is_unsure: bool = False


class TransactionList(BaseModel):
    total: int
    transactions: list[TransactionOut]


class RuleIn(BaseModel):
    """File everything whose merchant or name contains ``pattern`` under a
    category."""

    pattern: str = Field(min_length=2, max_length=200)
    match_type: Literal["contains", "regex"] = "contains"
    category_primary: str = Field(min_length=1, max_length=100)
    category_detailed: str | None = Field(default=None, max_length=100)

    @field_validator("pattern", "category_primary")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 2:
            raise ValueError("too short")
        return v

    @model_validator(mode="after")
    def _regex_compiles(self) -> "RuleIn":
        if self.match_type == "regex":
            try:
                re.compile(self.pattern)
            except re.error as e:
                raise ValueError(f"not a valid regular expression: {e}") from e
        return self


class RuleOut(BaseModel):
    id: int
    pattern: str
    match_type: str
    category_primary: str
    category_detailed: str | None
    category_label: str
    enabled: bool
    # Transactions it files now. A rule higher up may have claimed some it
    # would match.
    count: int


class RuleChange(BaseModel):
    rules: list[RuleOut]
    # Transactions, of any date, whose category changed because of it.
    changed: int


class RuleMatches(BaseModel):
    total: int
    # Of those, the ones corrected by hand, which stay as they are.
    corrected: int
    names: list[str]


class CategoryChoice(BaseModel):
    label: str
    category_primary: str
    category_detailed: str | None = None


class CategoryChoices(BaseModel):
    """What a transaction can be filed under, one group of the chart."""

    group: str
    items: list[CategoryChoice]


class OverrideRequest(BaseModel):
    category_primary: str
    category_detailed: str | None = None


# --- Sankey ----------------------------------------------------------------
class SankeyLink(BaseModel):
    source: str
    target: str
    value: float


class SankeyNode(BaseModel):
    name: str


class SankeyResponse(BaseModel):
    month: str  # "YYYY-MM"
    nodes: list[SankeyNode]
    links: list[SankeyLink]
    total_income: float
    total_spending: float


# --- Ledger ------------------------------------------------------------------
class LedgerAccount(BaseModel):
    """One running balance on the ledger.

    ``cash`` is money held (checking, pooled, or another bank account);
    ``debt`` is owed (a card, a loan, or a bill carrying a balance), so it
    goes down as payments reach it and up as charges land on a card.
    """

    key: str
    name: str
    kind: Literal["cash", "debt"]
    start_balance: Decimal
    end_balance: Decimal
    # Cash accounts: the lowest the balance reaches, and when.
    low_point: Decimal | None = None
    low_point_date: date | None = None
    # Bank accounts other than checking: savings kept back from the bills drawn
    # from it, and what is added each payday (models.Account.save_per_paycheck).
    reserved: Decimal = Decimal("0")
    save_per_paycheck: Decimal | None = None
    save_deposit_since: date | None = None


class LedgerEntry(BaseModel):
    date: date
    # "earmark" is checking money set aside on a payday and moved to the
    # savings (or other) account a later bill is drawn from — see
    # services.ledger._earmarks. "save" is the set amount moved there each
    # payday on top of that; with no from_key, payroll sent it there itself.
    kind: Literal["payment", "paycheck", "transfer", "earmark", "save"]
    name: str
    amount: Decimal | None = None
    # Exactly one of these, by kind.
    payment: UpcomingPayment | None = None
    inflow: Paycheck | None = None
    # The account the money leaves (or the card it is charged to), and its
    # balance straight before and straight after. An entry that moves nothing
    # (already paid, amount unknown) shows the same balance on both sides;
    # both are null only for an account with no balance to track.
    from_key: str | None = None
    from_name: str | None = None
    from_before: Decimal | None = None
    from_balance: Decimal | None = None
    # The account the money reaches: the card or loan being paid down, or the
    # bank account a paycheck or transfer lands in.
    to_key: str | None = None
    to_name: str | None = None
    to_before: Decimal | None = None
    to_balance: Decimal | None = None


class LedgerResponse(BaseModel):
    start: date
    end: date
    accounts: list[LedgerAccount]
    entries: list[LedgerEntry]
    paychecks: list[Paycheck]
    transfers_in: list[Paycheck]


# --- Net worth ---------------------------------------------------------------
HoldingKind = Literal["asset", "debt"]


class HoldingIn(BaseModel):
    name: str = Field(min_length=1)
    kind: HoldingKind
    category: str = Field(min_length=1)
    # Positive either way: what an asset is worth, what a debt has left.
    value: Decimal = Field(ge=0)
    # Defaults to today.
    as_of: date | None = None
    secured_by_id: int | None = None
    # Debts only.
    apr: Decimal | None = Field(default=None, ge=0, le=100)
    stream_id: str | None = None
    notes: str | None = None


class HoldingUpdate(BaseModel):
    """Partial update: only the fields sent are changed. A new value is
    recorded at as_of (default today), keeping the old one in the history."""

    name: str | None = Field(default=None, min_length=1)
    category: str | None = Field(default=None, min_length=1)
    value: Decimal | None = Field(default=None, ge=0)
    as_of: date | None = None
    secured_by_id: int | None = None
    # Debts only.
    apr: Decimal | None = Field(default=None, ge=0, le=100)
    stream_id: str | None = None
    notes: str | None = None


class HoldingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    kind: HoldingKind
    category: str
    value: Decimal
    as_of: date
    secured_by_id: int | None = None
    apr: Decimal | None = None
    stream_id: str | None = None
    notes: str | None = None


class NetWorthLine(BaseModel):
    """One thing owned or owed, linked or entered by hand."""

    source: Literal["linked", "manual", "bill"]
    # account_id for a linked account, the holding's or the bill's id otherwise.
    ref_id: str
    name: str
    kind: HoldingKind
    category: str
    value: Decimal
    as_of: date | None = None
    detail: str | None = None
    holding: HoldingOut | None = None


class Equity(BaseModel):
    """An asset less the debts secured on it: the home less the mortgage."""

    name: str
    value: Decimal
    owed: Decimal
    equity: Decimal


class NetWorthPoint(BaseModel):
    month: str
    on: date
    assets: Decimal
    debts: Decimal
    net_worth: Decimal
    # Linked bank accounts less linked cards: the part that moves with
    # everyday spending.
    liquid: Decimal


class MonthFlow(BaseModel):
    """A month's money in and out, and where any shortfall came from."""

    month: str
    # True for the month in progress.
    partial: bool
    income: Decimal
    essential: Decimal
    debt: Decimal
    other: Decimal
    spending: Decimal
    # Income less spending: positive saved, negative short.
    net: Decimal
    # Change in the bank accounts' balances.
    cash_change: Decimal
    # Charged to cards, and paid onto them (payments, refunds).
    card_charged: Decimal
    card_paid: Decimal
    # Charged less paid: positive is new card debt.
    card_change: Decimal


class CommitmentLine(BaseModel):
    """A regular payment, as a monthly figure."""

    source: Literal["card", "recurring", "bill"]
    ref_id: str
    name: str
    commitment: Commitment
    # False when the class was guessed from the category.
    chosen: bool
    monthly: Decimal
    frequency: str | None = None
    # Cards and manual debts: what is left to pay.
    owed: Decimal | None = None


class NetWorthResponse(BaseModel):
    as_of: date
    assets: Decimal
    debts: Decimal
    net_worth: Decimal
    lines: list[NetWorthLine]
    equity: list[Equity]
    history: list[NetWorthPoint]
    months: list[MonthFlow]
    commitments: list[CommitmentLine]


# --- Budgets -----------------------------------------------------------------
class BudgetIn(BaseModel):
    group: str = Field(min_length=1)
    # None = the whole group.
    item: str | None = None
    amount: Decimal = Field(gt=0)


class BudgetUpdate(BaseModel):
    amount: Decimal = Field(gt=0)


class BudgetCharge(BaseModel):
    transaction_id: str
    date: date
    name: str
    amount: Decimal
    pending: bool


class BudgetOut(BaseModel):
    id: int
    group: str
    item: str | None
    name: str
    amount: Decimal
    spent: Decimal
    # Negative once over.
    remaining: Decimal
    # What would be spent by today at an even pace through the month.
    pace: Decimal
    # The biggest charges this month, largest first.
    charges: list[BudgetCharge]


class CategoryItem(BaseModel):
    item: str
    # Spent a month on average over the last three full months.
    average: Decimal


class CategoryGroup(BaseModel):
    group: str
    average: Decimal
    items: list[CategoryItem]


class AlertSettings(BaseModel):
    # False when the server has no ntfy configured.
    available: bool
    enabled: bool
    server: str | None = None
    topic: str | None = None
    # Opens the topic in a browser, or the ntfy app where it is installed.
    subscribe_url: str | None = None


class BudgetsResponse(BaseModel):
    month: str
    days_in_month: int
    day: int
    budgets: list[BudgetOut]
    total_amount: Decimal
    total_spent: Decimal
    categories: list[CategoryGroup]
    alerts: AlertSettings


class AlertSettingsIn(BaseModel):
    enabled: bool


WhatIf = Annotated[Decimal, Field(ge=0, le=1_000_000)]


class RoadmapIn(BaseModel):
    """What to project, and any what-ifs on top of the plan."""

    months: int = Field(default=24, ge=1, le=60)
    # Sent to debt now, and every month after.
    once: Decimal = Field(default=Decimal("0"), ge=0, le=1_000_000)
    extra: Decimal = Field(default=Decimal("0"), ge=0, le=1_000_000)
    # Move a cleared debt's payment on to the next one.
    roll: bool = True
    # By debt ref_id: a monthly payment, or monthly spending on it, to use in
    # place of the plan's from next month on.
    payments: dict[str, WhatIf] = {}
    charges: dict[str, WhatIf] = {}


class RoadmapDebt(BaseModel):
    ref_id: str
    name: str
    group: Literal["cards", "loans"]
    # The rate now. Null when unknown, and then no interest is added.
    rate: Decimal | None = None
    # The rate once a promo ends.
    base_rate: Decimal | None = None
    promo_ends_on: date | None = None
    # The plan's monthly payment; null when none is known.
    payment: Decimal | None = None
    # Recurring payments charged to it, averaged over the months shown.
    # Its autopay pays the whole statement, so nothing is carried.
    pays_in_full: bool = False
    monthly_charges: Decimal = Decimal("0")
    # Cards: the middle one of the last three full months.
    typical_payment: Decimal | None = None
    typical_charges: Decimal | None = None
    # One per date in RoadmapResponse.dates.
    balances: list[Decimal]
    interest: Decimal
    # The end of the month it reaches zero to stay, and the same without the
    # what-ifs.
    clear_on: date | None = None
    plan_clear_on: date | None = None


class RoadmapSavings(BaseModel):
    ref_id: str
    name: str
    # Counts only what is set aside, not money passing through to bills.
    set_aside: bool
    balances: list[Decimal]


class RoadmapMonth(BaseModel):
    """Where a typical month's income goes under the plan, before any what-if:
    the average of the next full months, up to a year of them."""

    income: Decimal
    # Paid from the bank; what is charged to a card is in that card's payment.
    bills: Decimal
    # Cards, loans and the mortgage.
    debt: Decimal
    savings: Decimal
    # Spent straight from bank accounts on nothing above: the middle one of
    # the last three full months.
    everyday: Decimal
    # Negative when more goes out than comes in.
    left: Decimal


class RoadmapResponse(BaseModel):
    # Today, then the end of this month and of each one after.
    dates: list[date]
    debts: list[RoadmapDebt]
    savings: list[RoadmapSavings]
    # Interest charged over the whole period.
    interest: Decimal
    # The plan as it stands, with no what-ifs, to compare with.
    plan_cards: list[Decimal]
    plan_loans: list[Decimal]
    plan_interest: Decimal
    missing: list[UnknownDebt]
    # Null when no paychecks are known yet.
    month: RoadmapMonth | None = None
