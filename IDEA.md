---
status: deployed
progress: 96
---

# Hench

Self-hosted personal finance dashboard. Plaid pulls bank transactions; the UI renders a monthly Sankey cash-flow chart plus a transactions table with inline category overrides. FastAPI + async SQLAlchemy + CNPG Postgres, Svelte 5 + ECharts, deployed to K3s by ArgoCD.

Running against Plaid **production** since 2026-08-03. Production keys live in OpenBao at `hench/plaid`; the chart pointed at the sandbox host until then, which made every `/link/create_link_token` return 500 on `INVALID_API_KEYS` (Plaid issues a separate secret per environment). Chase is linked and holds real data — 6 accounts, 3 credit-card liabilities, ~300 transactions. The whole vhost sits behind Cloudflare Access (Google login, one allow-listed email), and the API re-verifies the Access JWT itself so nothing reaching Traefik around the tunnel gets in. Before any auth landed the FQDN was public and anyone who knew the hostname could read the lot. Secrets come from OpenBao through the `openbao-k8s-backend` ClusterSecretStore (Kubernetes auth, no per-namespace token). `fernet_key` must never be rotated casually — it encrypts Plaid access tokens at rest, so replacing it orphans every linked Item.

Full review notes, including the reasoning behind the open items, are in `REVIEW.md`.

## Direction

The end goal is not just retrospective spending analysis. It is a forward-looking
planner: upcoming bills and due dates, current balances, predicted paydays, and a
what-if that answers "if I pay more than the minimum on this card, what am I left
with?" The Sankey stays as the backward-looking view over a closed month; the
planner is a separate forecast of dated cash events over a horizon.

That decomposes into a cash-flow forecast engine plus the data it needs:

| Input | Plaid source | State |
|-------|--------------|-------|
| Spending history | `/transactions/sync` | built |
| Current balances | `/accounts/balance/get` | built — `Account` balance columns, `GET /accounts` |
| Bills, due dates, APR, minimum payments | `/liabilities/get` | built — `Liability`, nested on `GET /accounts` |
| Paydays and subscriptions | `/transactions/recurring/get` | built — `RecurringStream`, `GET /recurring`; stays empty until ~90d of history |
| Leftover after overpaying | derived amortization | built — Roadmap tab, `POST /roadmap`; dated balances in `GET /ledger` |

Two ordering constraints matter. The products requested at Link time govern what
an Item can pull, so `liabilities` must be consented **before** any bank is
linked or every institution needs re-authenticating through update mode;
`additional_consented_products` gets that consent without restricting which
institutions Link offers or billing until the endpoint is called. And recurring
streams need transaction history Plaid does not have yet, so paydays and
subscription bills stay empty for the first few months while balances and
liabilities populate immediately on link.

## Todos

- [x] Plaid Link connect flow
- [x] Plaid Link update mode for re-auth
- [x] Cursor-based /transactions/sync with idempotent upserts on Plaid natural keys
- [x] Fernet encryption of Plaid access tokens at rest
- [x] Transactions list with filters, search and pagination
- [x] Per-transaction category overrides in their own table
- [x] Monthly Sankey cash-flow chart
- [x] Month and category selectors
- [x] Nightly sync CronJob
- [x] On-demand sync endpoint and UI button
- [x] Plaid webhook receiver for SYNC_UPDATES_AVAILABLE
- [x] Helm chart covering API, frontend, CNPG cluster, Traefik ingress and ESO
- [x] Alembic migrations in an init container
- [x] CI/CD build, push, tag bump and ArgoCD rollout
- [x] Secrets via the openbao-k8s-backend ClusterSecretStore
- [x] Confirm whether hench.nickknows.net answers off-network, since every route is unauthenticated — it did, unauthenticated, serving real Chase data over Cloudflare
- [x] Put auth in front of the API via Traefik forwardAuth, an OIDC proxy or a LAN-only ingress — Traefik BasicAuth over the whole vhost, htpasswd from OpenBao at hench/basicauth
- [x] Add NetworkPolicies so the API and database are not reachable from other namespaces — in-cluster pods could hit hench-backend:8000 directly and bypass ingress BasicAuth entirely
- [x] Replace ingress BasicAuth with Cloudflare Access or an OIDC proxy, since basic auth has no session, no MFA and one shared credential — Cloudflare Access with Google login, allow-listed to one email; BasicAuth templates kept but disabled
- [x] Consider authenticating the API itself rather than only at the ingress, since NetworkPolicy is now the only thing preventing an in-cluster bypass — backend verifies the Cf-Access-Jwt-Assertion signature, audience and email on every route but /health, and refuses to start in production without it
- [ ] Encrypt the CNPG volume at rest: rook-ceph-block has no encrypted:true, so transactions, balances, masks and liabilities sit in plaintext on the OSDs (Plaid access tokens are Fernet-encrypted and unaffected)
- [ ] Restore Plaid webhook delivery, which Cloudflare Access and the API token check now block — needs an Access bypass and API exemption for /api/webhook plus Plaid-Verification JWT checking, so sync is nightly-only until then
- [x] Fix the UI not re-rendering after a sync or a bank link: App.svelte reloads only months and items, while Sankey and Transactions re-fetch solely on a month prop change
- [x] Verify the Plaid-Verification JWT on the webhook, which is currently unchecked
- [x] Flag a bank connection as broken when a sync hits ITEM_LOGIN_REQUIRED (not only from the blocked webhook), and show a red Fix button that repairs it in update mode
- [x] Merge a bank linked again from scratch into its old Item, so a re-link does not double every account, paycheck and payment (`python -m app.cli merge` for one already doubled)
- [x] Send budget alerts by percent spent (50, 75, 85, 90, 95, 100 and beyond) and check for new transactions several times a day
- [x] Plan for cards whose autopay pays the full statement, not the last amount paid
- [x] Drop the unused alerted_transactions table once the percent-based budget alerts have rolled out
- [x] Let payroll send the payday savings straight to the savings account, from a set first split paycheck
- [x] Put a set amount into savings every payday on top of the bills paid from it, kept back from those bills as it builds up
- [x] Keep recurring payments the new connection has not detected yet when a bank is re-linked, follow them from transactions, and let Plaid's own stream take over once it finds them
- [x] Fix sync_all error handling, which leaves the session in pending-rollback so one bad Item fails the rest
- [x] Make category filtering honour overrides instead of matching only category_primary and pfc_primary
- [x] Add a way to create rules, since the Rule table and categorize() exist but nothing writes to them
- [x] Add a recategorize backfill CLI, because rules currently apply only at sync time
- [x] Add a ScheduledBackup for CNPG, since spec.backup is set but nothing triggers a snapshot
- [x] Add backend tests for categorize, build_sankey, _asyncpg_url and sync upsert idempotency
- [x] Run tests and lint in CI ahead of the image build
- [x] Request Plaid production access and write a production secret to hench/plaid
- [x] Point PLAID_ENV at production, since production keys against the sandbox host return INVALID_API_KEYS
- [x] Register https://hench.nickknows.net as an allowed redirect URI in the Plaid dashboard
- [x] Set PLAID_REDIRECT_URI in the chart, without which OAuth banks will not link, but only after it is registered — an unregistered value fails with INVALID_FIELD
- [x] Consent to the liabilities product via additional_consented_products before linking any bank, so no institution needs re-auth later
- [x] Add balance columns to Account and populate them from /accounts/balance/get during sync
- [x] Add a Liability model and populate it from /liabilities/get, tolerating institutions that do not support the product
- [x] Add a RecurringStream model and populate it from /transactions/recurring/get, tolerating PRODUCT_NOT_READY until history accrues
- [x] Add hand-entered bills for what Plaid cannot see (rent, utilities, loans at unlinked lenders), with a Bills & debt view merging them with card liabilities and detected recurring outflows — `Bill`, `/bills`, `/upcoming`, `/debts`
- [x] Let accounts be renamed and detected recurring payments be hidden, since Chase names every card "CREDIT CARD" and Plaid detects card interest as a recurring bill — `nickname` and `hidden`, neither written by sync
- [x] Read the City of Longmont utility bill from its customer portal (no API; login from OpenBao hench/longmont), rate limited to one login per 6h and a day after a rejected password, with the due date estimated from payment history when the portal states none
- [x] Add /plan: checking less what is due before the next paycheck, plus the 30-day low point as the amount safe to send to the highest-APR debt
- [x] Read the Xcel gas bill from its "Reminder for your upcoming bill" emails over read-only Gmail OAuth (connected from the UI, token Fernet-encrypted), since Xcel's portal sits behind reCAPTCHA Enterprise
- [x] Register the Google OAuth client (hench/google in OpenBao) and connect Gmail from the Bills tab
- [x] Add a /forecast endpoint projecting dated cash events and a running balance to a horizon — /plan's low-point walk is the first cut of this
- [x] Add an extra-payment what-if over the forecast, returning payoff date, interest saved and cash left over
- [x] Add an allocation view for splitting income across bills, debt and savings
- [x] Surface the Plaid error_code and error_message on ApiException instead of an unhandled 500, which made INVALID_API_KEYS opaque to the UI
- [x] Add an unlink endpoint and UI, as Items cannot be removed once linked
- [x] Add an accounts endpoint, since /transactions takes account_id but nothing lists accounts
- [x] Break out income sources in the Sankey, where Income is a stub node with no inbound links
- [x] Fix the Mapped[float] annotation on Transaction.amount, which is Numeric(14,2) and already yields Decimal at runtime — the lie is the annotation, not the storage
- [x] Decide whether money crosses the API as a string rather than a float, since TransactionOut.amount and SankeyResponse coerce Decimal to float at the Pydantic boundary; harmless for a Sankey, lossy for amortization done client-side
- [x] Surface or drop pfc_confidence, which is stored and never used
- [x] Handle the Plaid Link CDN script failing to load, where undefined window.Plaid throws a raw TypeError
- [x] Replace $effect with onMount in App.svelte and surface loadMeta errors
- [x] Promote _month_bounds out of services.sankey, imported privately by routers.transactions
- [x] Fix the README pointer to deploy/argocd/hench.yaml, which lives in argo-k8s-stuff at personal/templates/hench.yaml
- [x] Drop the non-existent deploy/** path from build-deploy.yml paths-ignore
- [x] Update the README ESO section for the openbao-k8s-backend ClusterSecretStore
- [x] Stop one lender's payment marking another's as paid when the amounts are within 2%, which dropped a loan payment from the plan and overstated what was safe to send
- [x] Project cards paid at the minimum past the current cycle, instead of leaving those months out
- [x] Put every debt in one list with balance and rate (mortgage and unlinked loans included), since Total debt and Net worth leave them out
- [x] Add typical everyday card and checking spending to the forecast
- [x] Add a Roadmap tab projecting each card, loan and savings balance by month, as lines or stacked, with what-if payments and spending for each debt
- [x] Let corrections and rules pick the detailed category (Groceries), not just the broad one (Food And Drink), which the chart files under Coffee & Treats
