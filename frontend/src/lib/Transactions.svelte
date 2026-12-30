<script>
  import { api, fmtMoney } from "./api.js";
  import CategoryOptions from "./CategoryOptions.svelte";
  import Rules from "./Rules.svelte";

  let { month, reloadKey = 0 } = $props();

  let rows = $state([]);
  let total = $state(0);
  let categories = $state([]); // [{ group, items: [{ label, … }] }]
  let search = $state("");
  let editing = $state(null); // transaction_id currently being edited
  let error = $state(null);
  let category = $state(""); // an item, or "group:" and a group
  // The correction just made, to offer as a rule for the same merchant.
  let offer = $state(null);

  async function load() {
    error = null;
    const picked = category.startsWith("group:") ? { group: category.slice(6) } : { category };
    try {
      const [list, cats] = await Promise.all([
        api.transactions({ month, search, limit: 200, ...picked }),
        api.categories(),
      ]);
      rows = list.transactions;
      total = list.total;
      categories = cats;
    } catch (e) {
      error = String(e);
    }
  }

  async function applyOverride(txn, value) {
    editing = null;
    offer = null;
    try {
      if (value === "__clear__") {
        await api.clearCategory(txn.transaction_id);
      } else {
        const c = categories.flatMap((g) => g.items).find((i) => i.label === value);
        await api.setCategory(txn.transaction_id, c.category_primary, c.category_detailed);
        offer = { pattern: txn.merchant_name || txn.name || "", label: value };
      }
      await load();
    } catch (e) {
      error = String(e);
    }
  }

  let searchTimer;
  function onSearch() {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(load, 300);
  }

  $effect(() => {
    month; // re-run when month changes
    category; // ...or the category picked
    reloadKey; // ...and when the parent forces a reload after a sync or link
    load();
  });
</script>

<div class="tx">
  <div class="bar">
    <input
      type="search"
      placeholder="Search name or merchant…"
      bind:value={search}
      oninput={onSearch}
    />
    <select bind:value={category} aria-label="Category">
      <option value="">All categories</option>
      <CategoryOptions groups={categories} whole />
    </select>
    <span class="count">{total} transactions</span>
  </div>

  {#if error}<p style="color: var(--danger)">{error}</p>{/if}

  <Rules {categories} {offer} onChange={load} onOfferDone={() => (offer = null)} />

  <table>
    <thead>
      <tr>
        <th>Date</th>
        <th class="grow">Name</th>
        <th class="num">Amount</th>
        <th>Category</th>
      </tr>
    </thead>
    <tbody>
      {#each rows as t (t.transaction_id)}
        <tr class:pending={t.pending}>
          <td class="date">{t.date}</td>
          <td>
            {t.merchant_name || t.name}
            {#if t.pending}<span class="tag">pending</span>{/if}
          </td>
          <td class="num" class:income={t.amount < 0}>
            {fmtMoney(-t.amount)}
          </td>
          <td class="cat">
            {#if editing === t.transaction_id}
              <select
                onchange={(e) => applyOverride(t, e.target.value)}
                value={t.category_label}
                aria-label="Category for {t.merchant_name || t.name}"
              >
                {#if t.is_overridden}
                  <option value="__clear__">↺ Undo my change</option>
                {/if}
                <CategoryOptions groups={categories} />
              </select>
            {:else}
              <button class="chip" onclick={() => (editing = t.transaction_id)}>
                {t.category_label}
                {#if t.is_overridden}<span class="dot" title="Set by you">•</span>{/if}
                {#if t.is_unsure}<span class="dot" title="Plaid wasn't sure about this one">?</span>{/if}
              </button>
            {/if}
          </td>
        </tr>
      {/each}
    </tbody>
  </table>
</div>

<style>
  .tx {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 1rem;
  }
  .bar {
    display: flex;
    align-items: center;
    gap: 1rem;
    flex-wrap: wrap;
    margin-bottom: 0.75rem;
  }
  .bar input {
    flex: 1;
    max-width: 360px;
  }
  .count {
    color: var(--muted);
    font-size: 0.9rem;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.92rem;
  }
  th {
    text-align: left;
    color: var(--muted);
    font-weight: 600;
    padding: 0.5rem 0.6rem;
    border-bottom: 1px solid var(--border);
    white-space: nowrap;
  }
  td {
    padding: 0.45rem 0.6rem;
    border-bottom: 1px solid var(--panel-2);
  }
  /* The text column takes the spare width on a wide screen, so the figures
     stay together instead of spreading across it. */
  th.grow {
    width: 100%;
  }

  td.date {
    color: var(--muted);
    white-space: nowrap;
  }
  .num {
    text-align: right;
    font-variant-numeric: tabular-nums;
  }
  .income {
    color: var(--accent);
  }
  tr.pending {
    opacity: 0.6;
  }
  .tag {
    font-size: 0.7rem;
    color: var(--muted);
    border: 1px solid var(--border);
    border-radius: 4px;
    padding: 0 0.3rem;
    margin-left: 0.4rem;
  }
  .chip {
    padding: 0.2rem 0.55rem;
    border-radius: 999px;
    font-size: 0.82rem;
    white-space: nowrap;
  }
  .dot {
    color: var(--accent);
    margin-left: 0.2rem;
  }
</style>
