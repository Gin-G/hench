# AGENTS.md

hench: self-hosted, multi-user personal finance dashboard. Plaid bank sync, a monthly Sankey cash-flow chart, transactions with category overrides, bills/debts, a cash planner, budgets with ntfy phone alerts.

Project status, goals and the open to-do list live in [IDEA.md](IDEA.md). The IdeaBRD tracker app reads and writes that file, so keep its YAML frontmatter (`status`, `progress`) and the `## Todos` checkbox list format intact when you edit it, and tick or add to-dos there when your change completes or creates one.

This app holds real bank data in production (Plaid production env). Treat auth, tenancy and encryption code as high-risk.

## Stack

- Backend: Python 3.12, FastAPI, async SQLAlchemy (asyncpg) + Alembic, pydantic-settings, `plaid-python`, `cryptography` (Fernet), PyJWT (Cloudflare Access), OpenBao Transit for per-user data keys.
- Frontend: Svelte 5 SPA on Vite 5, ECharts; built to static files served by nginx.
- Infra: K3s, Helm chart, CNPG Postgres, ExternalSecrets from OpenBao (`openbao-k8s-backend` ClusterSecretStore), Traefik ingress behind Cloudflare Access, in-chart ntfy. Images on Docker Hub (`ncging/hench-backend`, `ncging/hench-frontend`).

## Layout

```
backend/app/main.py        FastAPI app (routes served at root, no /api prefix)
backend/app/routers/       accounts, rules, transactions, sankey, link (Plaid Link), sync (+ webhook), bills, budgets, networth, oauth (Google)
backend/app/services/      sync/enrich (Plaid), sankey, rules, bills, plan, roadmap, budgets, networth, longmont + xcel (utility bills), google, notify (ntfy)
backend/app/config.py      All settings, env-driven (see Run locally)
backend/app/tenancy.py     Session hook that scopes every query to the signed-in user
backend/app/access.py      Cloudflare Access JWT verification
backend/app/keys.py, crypto.py   Per-user data keys (OpenBao Transit or local Fernet) and field encryption
backend/app/cli.py         `python -m app.cli {sync,check,longmont,xcel,encrypt,recategorize,keys,users,merge}`
backend/app/certs/         Public Sectigo intermediate cert; the Longmont portal omits it from its chain, so longmont.py adds it
backend/alembic/versions/  Numbered migrations 0001_... to 0023_...
frontend/src/              App.svelte + lib/*.svelte views, lib/api.js
helm/hench/                Chart: backend, frontend, sync CronJob, CNPG cluster, ExternalSecrets, ingress/middleware, NetworkPolicy, ntfy
REVIEW.md                  Security/code review notes and design decisions
```

## Setup

```sh
cp .env.example .env     # PLAID_CLIENT_ID / PLAID_SECRET (sandbox), FERNET_KEY
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"   # for FERNET_KEY
```

Backend deps: `backend/requirements.txt`. Frontend: `cd frontend && npm ci`.

## Build

- `docker build backend` and `docker build frontend` (each directory is its own build context).
- Frontend bundle only: `cd frontend && npm run build` (outputs `dist/`).

## Test

```sh
cd backend
pip install -r requirements.txt -r requirements-test.txt
ruff check .
docker run -d --rm --name hench-test -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=hench_test -p 127.0.0.1:5433:5432 postgres:16
HENCH_TEST_DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5433/hench_test python -m unittest discover -s tests -t . -b
```

Without `HENCH_TEST_DATABASE_URL` the database tests (`tests/support.py`: rules, categories, chart, sync, removing a bank, monthly split) are skipped. They wipe that database, so its name must contain "test". CI runs them, `ruff` and the frontend build before any image is built, on pull requests too. There are no frontend tests.

## Run locally

```sh
docker compose up        # postgres:16 on :5432, API on :8000 (alembic upgrade head + uvicorn --reload), Vite on :5173
```

Open http://localhost:5173. Vite proxies `/api/*` to `VITE_API_TARGET` (default `http://localhost:8000`) and strips the prefix, mirroring the in-cluster Traefik `strip-api` middleware.

Env (all in `backend/app/config.py`): `DATABASE_URL`, `PLAID_CLIENT_ID`, `PLAID_SECRET`, `PLAID_ENV` (`sandbox|production`), `PLAID_PRODUCTS`, `PLAID_ADDITIONAL_CONSENTED_PRODUCTS`, `PLAID_REDIRECT_URI`, `PLAID_WEBHOOK_URL`, `FERNET_KEY`, `LONGMONT_USERNAME/PASSWORD`, `GOOGLE_CLIENT_ID/SECRET/REDIRECT_URI`, `CF_ACCESS_TEAM_DOMAIN`, `CF_ACCESS_AUD`, `CF_ACCESS_ALLOWED_EMAILS`, `HENCH_OWNER_EMAIL`, `OPENBAO_*`, `NTFY_URL/PUBLIC_URL/TOKEN`, `HENCH_APP_URL`, `CORS_ORIGINS`, `LOG_LEVEL`. With the CF Access and OpenBao vars unset, local dev runs without Access auth and wraps user keys with `FERNET_KEY`; production refuses to start that way.

## Deploy

- Push to `main` triggers `.github/workflows/build-deploy.yml` (skipped for `helm/**`, `**.md`): builds both images tagged `sha-<7>` plus `latest`, then `yq`-bumps `.backend.image.tag` / `.frontend.image.tag` in `helm/hench/values.yaml` and commits with `[skip ci]`. Needs repo secrets `DOCKERHUB_USERNAME`, `DOCKERHUB_TOKEN`.
- ArgoCD syncs the chart. The Application manifest lives in `Gin-G/argo-k8s-stuff` at `personal/templates/hench.yaml` per IDEA.md (README's `deploy/argocd/hench.yaml` does not exist here).
- In-cluster: an init container runs `alembic upgrade head && python -m app.cli encrypt`; the CronJob runs `python -m app.cli sync` at 07:00 UTC, and a second one runs `check` (new transactions and budget alerts only) through the day.
- Secrets come from OpenBao paths named in `helm/hench/values.yaml` (`hench/plaid`, `hench/access`, `hench/google`, `hench/longmont`, `hench/ntfy`). One-time OpenBao Transit policy/role setup and ntfy user/token setup are in README.md.
- Ops: `kubectl -n hench rollout restart deploy/hench-backend` after an ExternalSecret changes (or annotate the ExternalSecret with `force-sync`).

## Conventions

- Schema changes: add a new numbered Alembic revision under `backend/alembic/versions/` (`NNNN_description.py`). Migrations run automatically on deploy.
- Every query must run with a user in scope (`tenancy.py`); a query without one fails by design. New user-owned tables need the same scoping, and identifying text columns need per-user encryption (see `crypto.py`/`keys.py`; amounts and dates stay plaintext so SQL can sum them).
- Plaid natural keys (`item_id`, `account_id`, `transaction_id`) are primary keys, which keeps sync idempotent.
- Plaid sign convention is kept: positive = money out. `services/sankey.py` depends on it.
- Category names shown, filtered by and offered come from `services/groups.py` (`place_of`, `choices`), the same as the chart and budgets. Item names must stay unique across groups.
- Everything owed is `services.bills.build_debts`: linked accounts, bills with a balance, and holdings of kind debt (`holding:<id>`, with `apr` and the `stream_id` of the detected payment that pays them). Loans only seen being paid are in `unknown`, outside the totals.
- The category in force is `services.sankey.effective`: a correction by hand, then a rule, then Plaid. Use it rather than reading the columns. Any change to the rules refiles every transaction (`services/rules.recategorize`).
- Money is Decimal (a string in JSON) wherever it feeds a calculation; transactions and the Sankey send floats, for display only.
- Manual corrections (category overrides, account `nickname`, `hidden`) live where sync never writes them.
- API routes at root; `/api` is stripped by Traefik in-cluster and by Vite locally. Change both or neither.
- Image tags in `helm/hench/values.yaml` are written by CI; don't hand-edit them.

## Gotchas

- Never rotate `fernet_key` casually: it encrypts Plaid access tokens, and replacing it orphans every linked Item (forces re-link).
- Plaid issues a separate secret per environment; production keys against the sandbox host return `INVALID_API_KEYS`.
- Products consented at Link time are fixed per Item; add new ones to `PLAID_ADDITIONAL_CONSENTED_PRODUCTS` before linking, or every bank needs update-mode re-auth.
- `PLAID_REDIRECT_URI` must be registered in the Plaid dashboard before it is set, or Link fails with `INVALID_FIELD`. It is set from `frontend.fqdn`; the return trip (`?oauth_state_id=`) is picked up in `App.svelte` and finished by `Link.svelte`.
- Plaid webhooks reach `/api/webhook` through a Cloudflare Access application of its own ("hench Plaid webhook", bypass for that path only); the API lets that one path past its Access check and verifies Plaid's signature instead (`app/plaid_webhook.py`). To test it for real, call `/item/webhook/update` with the same URL: Plaid answers with `WEBHOOK_UPDATE_ACKNOWLEDGED`.
- The Longmont portal fetch is rate-limited (one login per 6h, a day's backoff after a rejected password). Don't loop it.
- Linking a bank that is already linked makes a new Item with new account and transaction ids. `/link/exchange` merges the old Item into it (`services/relink.py`); repairing a broken connection should go through update mode (the red Fix button) instead. For an Item that was doubled before the merge existed, run `python -m app.cli merge OLD NEW [--pair OLDMASK=NEWMASK]`. It is a dry run until you pass `--apply`.
- The backend won't start until the access ExternalSecret exists.

## Other docs

- [README.md](README.md): local dev, deploy, users/per-user encryption, OpenBao and ntfy setup
- [REVIEW.md](REVIEW.md): review findings and "Decisions worth remembering"
- [IDEA.md](IDEA.md): direction (forecast/planner) and to-dos
