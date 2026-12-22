<script>
  import { api } from "./lib/api.js";
  import Bills from "./lib/Bills.svelte";
  import Budgets from "./lib/Budgets.svelte";
  import Link from "./lib/Link.svelte";
  import NetWorth from "./lib/NetWorth.svelte";
  import Roadmap from "./lib/Roadmap.svelte";
  import Sankey from "./lib/Sankey.svelte";
  import Transactions from "./lib/Transactions.svelte";

  // ?view=bills opens a tab directly — the Gmail connect flow comes back
  // that way. The query string is then dropped so a reload starts clean.
  const params = new URLSearchParams(location.search);
  let view = $state(
    ["sankey", "transactions", "budgets", "bills", "roadmap", "networth"].includes(params.get("view")) ? params.get("view") : "sankey"
  );
  const gmailResult = params.get("gmail");
  if (location.search) history.replaceState(null, "", location.pathname);
  let months = $state([]);
  let month = $state(new Date().toISOString().slice(0, 7));
  let items = $state([]);
  let me = $state(null);
  let syncing = $state(false);
  // Bumped to force Sankey and Transactions to re-fetch. They reload on a
  // month change alone, so after a sync or a fresh link — where month does not
  // change — they would otherwise keep showing whatever they fetched on mount,
  // making a successful sync look like it pulled nothing.
  let reloadKey = $state(0);

  async function loadMeta() {
    const [m, it] = await Promise.all([api.months(), api.items()]);
    months = m.length ? m : [month];
    if (!m.includes(month) && m.length) month = m[0];
    items = it;
  }

  // Refresh the metadata *and* the child views. Only for explicit actions that
  // change server-side data — the mount path calls loadMeta directly, so the
  // children are not made to fetch twice on first load.
  async function reload() {
    await loadMeta();
    reloadKey += 1;
  }

  async function sync() {
    syncing = true;
    try {
      await api.syncNow();
      await reload();
    } finally {
      syncing = false;
    }
  }

  function refresh() {
    reload();
  }

  // Connections the bank has cut off: nothing at them updates until the
  // user signs in again, so every balance shown for them is going stale.
  let broken = $derived(items.filter((it) => it.status === "login_required"));

  function since(ts) {
    if (!ts) return "a while";
    const days = Math.floor((Date.now() - new Date(ts)) / 86400000);
    if (days < 1) return "today";
    return days === 1 ? "1 day" : `${days} days`;
  }

  $effect(() => {
    loadMeta();
    api.me().then((m) => (me = m)).catch(() => {});
  });
</script>

<header>
  <div class="brand">
    <img class="logo" src="/logo.png" alt="" width="32" height="32" /> hench
  </div>
  <div class="connections">
    {#each items as it}
      <span
        class="item"
        class:warn={it.status === "login_required"}
        title={it.last_synced_at ? `Last synced ${new Date(it.last_synced_at).toLocaleString()}` : "Never synced"}
      >
        {it.status === "login_required" ? "⚠ " : ""}{it.institution_name || it.item_id.slice(0, 8)}
      </span>
    {/each}
    <Link onDone={refresh} />
    <button onclick={sync} disabled={syncing}>{syncing ? "Syncing…" : "Sync now"}</button>
    {#if me}<span class="who" title="Signed in; you see only your own accounts">{me.email}</span>{/if}
  </div>
</header>

<main>
  {#each broken as it (it.item_id)}
    <div class="disconnected" role="alert">
      <div>
        <strong>{it.institution_name || "A bank"} is disconnected.</strong>
        Its balances and transactions stopped updating
        {since(it.last_synced_at) === "today" ? "today" : `${since(it.last_synced_at)} ago`},
        so what you see here for it is out of date. Sign in to fix it. This repairs
        the same connection, so nothing is duplicated.
      </div>
      <Link
        itemId={it.item_id}
        label={`Fix ${it.institution_name || "connection"}`}
        danger
        onDone={refresh}
      />
    </div>
  {/each}
  <div class="controls">
    <div class="tabs">
      <button class:active={view === "sankey"} onclick={() => (view = "sankey")}>
        Cash flow
      </button>
      <button
        class:active={view === "transactions"}
        onclick={() => (view = "transactions")}
      >
        Transactions
      </button>
      <button class:active={view === "budgets"} onclick={() => (view = "budgets")}>
        Budgets
      </button>
      <button class:active={view === "bills"} onclick={() => (view = "bills")}>
        Bills &amp; debt
      </button>
      <button class:active={view === "roadmap"} onclick={() => (view = "roadmap")}>
        Roadmap
      </button>
      <button class:active={view === "networth"} onclick={() => (view = "networth")}>
        Net worth
      </button>
    </div>
    {#if view === "sankey" || view === "transactions"}
      <label>
        Month
        <select bind:value={month}>
          {#each months as m}<option value={m}>{m}</option>{/each}
        </select>
      </label>
    {/if}
  </div>

  {#if view === "sankey"}
    <Sankey {month} {reloadKey} />
  {:else if view === "transactions"}
    <Transactions {month} {reloadKey} />
  {:else if view === "budgets"}
    <Budgets {reloadKey} />
  {:else if view === "roadmap"}
    <Roadmap {reloadKey} />
  {:else if view === "networth"}
    <NetWorth {reloadKey} />
  {:else}
    <Bills {reloadKey} {gmailResult} />
  {/if}
</main>

<style>
  header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 0.9rem 1.5rem;
    border-bottom: 1px solid var(--border);
    background: var(--panel);
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    font-size: 1.2rem;
    font-weight: 700;
    letter-spacing: 0.02em;
    color: var(--gold);
  }
  .who {
    color: var(--muted, #888);
    font-size: 0.85rem;
    max-width: 14rem;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .logo {
    display: block;
    width: 32px;
    height: 32px;
  }
  .connections {
    display: flex;
    align-items: center;
    gap: 0.6rem;
    flex-wrap: wrap;
  }
  .item {
    font-size: 0.85rem;
    color: var(--muted);
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
  }
  .item.warn {
    color: var(--danger);
    font-weight: 600;
  }
  .disconnected {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 1rem;
    margin-bottom: 1rem;
    padding: 0.8rem 1rem;
    border: 1px solid var(--danger);
    border-left-width: 4px;
    border-radius: 6px;
    background: color-mix(in srgb, var(--danger) 12%, var(--panel));
  }
  .disconnected strong {
    color: var(--danger);
  }
  /* Most of a big monitor, never narrower than 1100px. */
  main {
    max-width: max(1100px, 90vw);
    margin: 0 auto;
    padding: 1.5rem;
  }
  .controls {
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 0.75rem;
    margin-bottom: 1rem;
    min-height: 2.3rem;
  }
  .tabs button {
    border-radius: 0;
    border-right: none;
  }
  .tabs button:first-child {
    border-radius: 7px 0 0 7px;
  }
  .tabs button:last-child {
    border-radius: 0 7px 7px 0;
    border-right: 1px solid var(--border);
  }
  .tabs button.active {
    background: var(--accent-dim);
    color: var(--accent);
    border-color: var(--accent);
  }
  label {
    color: var(--muted);
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }
</style>
