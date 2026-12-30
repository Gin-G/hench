# Review notes — 2026-07-30

Reasoning behind the open items in `IDEA.md`. That file is parsed by IdeaBRD
and has to stay a short intro plus a flat `## Todos` list, so the detail lives
here.

## The API is unauthenticated and appears to be internet-facing

The single largest open item. `main.py` and the README both state auth is
"network-level only (single-user homelab)", but the chart publishes
`hench.nickknows.net` through Traefik with an external-dns target of a routable
address and a Let's Encrypt cert. If that host resolves and answers from the
public internet, then so does all of this, with no credential:

- `GET /api/transactions` — every transaction, amount, merchant and account
- `POST /api/sync` — anyone can trigger Plaid syncs
- `POST /api/webhook` — unverified; can flag Items `login_required`
- `POST /api/link/create_link_token` — mints Plaid Link tokens

**Confirm the exposure first** — curl the FQDN from off-network. If it answers,
pick one: a Traefik `forwardAuth`/basic-auth middleware, an OIDC proxy, or
restricting the ingress to the LAN and reaching it over Tailscale. `main.py` is
already structured so middleware can be added without touching routers.

The webhook endpoint has to stay publicly reachable for Plaid to deliver
`SYNC_UPDATES_AVAILABLE`, so it needs signature verification rather than
network restriction.

## Plaid webhook JWT verification is not implemented

`routers/sync.py` flags this in a comment. The `Plaid-Verification` header is
never checked, so any POST with a known `item_id` can trigger a sync or mark an
Item as needing re-auth.

## Production Plaid readiness

- `PLAID_REDIRECT_URI` is supported by `config.py` but never set by the chart.
  OAuth institutions (most large US banks) will not link without a registered
  redirect URI — this blocks real-bank linking, not just polish

## Smaller items

Done; see IDEA.md.

## Decisions worth remembering

- Plaid natural keys (`item_id`, `account_id`, `transaction_id`) are the
  primary keys, which is what makes re-running a sync idempotent.
- Plaid's sign convention is kept as-is: **positive = money out**, negative =
  money in. `services/sankey.py` depends on this.
- Overrides live in their own table rather than a column, so a sync can refresh
  every synced field without clobbering manual corrections.
- The API serves routes at root; `/api` is stripped by the Traefik `strip-api`
  middleware in-cluster and by the Vite proxy locally. Changing one means
  changing the other.
- CI commits image-tag bumps back to `main` with `[skip ci]`, and
  `paths-ignore` keeps chart-only pushes from rebuilding images.
- `fernet_key` encrypts Plaid access tokens in Postgres. Rotating it orphans
  every linked Item and forces a re-link through Plaid Link.
- Backups: the homelab's nightly `db-backup` job dumps this database, so there is no
  CNPG `ScheduledBackup`. The chart's `spec.backup` triggers nothing by itself.
- Category rules are applied to every transaction whenever one changes, so the
  past and the future are always filed the same way.
- Removing a bank deletes nothing here unless Plaid ends the connection too.
