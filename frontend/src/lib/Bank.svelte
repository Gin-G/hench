<script>
  // A connected bank in the header. Clicking it shows when it last updated,
  // and lets it be removed, after saying what goes with it.
  import { api } from "./api.js";

  let { item, onRemoved = () => {} } = $props();
  let open = $state(false);
  let contents = $state(null);
  let busy = $state(false);
  let error = $state(null);

  const name = $derived(item.institution_name || item.item_id.slice(0, 8));
  const broken = $derived(item.status === "login_required");

  function toggle() {
    open = !open;
    contents = error = null;
  }

  async function run(work) {
    busy = true;
    error = null;
    try {
      await work();
    } catch (e) {
      error = e.message;
    } finally {
      busy = false;
    }
  }
  const ask = () => run(async () => (contents = await api.bankContents(item.item_id)));
  const remove = () => run(async () => { await api.removeBank(item.item_id); onRemoved(); });
</script>

<svelte:window onkeydown={(e) => e.key === "Escape" && open && !busy && toggle()} />

<span class="bank">
  <button class="name" class:warn={broken} onclick={toggle} aria-expanded={open}>
    {broken ? "⚠ " : ""}{name}
  </button>
  {#if open}
    <div class="panel" role="group" aria-label={name}>
      <p>{item.last_synced_at ? `Last updated ${new Date(item.last_synced_at).toLocaleString()}` : "Never updated"}</p>
      {#if contents}
        <p>
          <strong>Remove {name}?</strong> This disconnects it at Plaid and deletes
          {contents.accounts.length === 1 ? "its account" : `its ${contents.accounts.length} accounts`}
          ({contents.accounts.join(", ")}) and {contents.transactions.toLocaleString()} transactions{contents.since ? ` going back to ${contents.since}` : ""},
          with your categories, rates and notes on them. It can't be undone, and connecting again
          may not bring back all the history.
        </p>
        <div class="actions">
          <button onclick={toggle} disabled={busy}>Keep it</button>
          <button class="danger" onclick={remove} disabled={busy}>{busy ? "Removing…" : "Delete it all"}</button>
        </div>
      {:else}
        <button onclick={ask} disabled={busy}>Remove this bank…</button>
      {/if}
      {#if error}<p class="error">{error}</p>{/if}
    </div>
  {/if}
</span>

<style>
  .name {
    background: none;
    border-color: transparent;
    padding: 0.2rem 0.4rem;
    font-size: 0.85rem;
    color: var(--muted);
  }
  .name.warn {
    color: var(--danger);
    font-weight: 600;
  }
  .panel {
    position: absolute;
    z-index: 20;
    /* From the header, so it stays on the screen wherever the name is. */
    top: calc(100% + 0.4rem);
    right: 1rem;
    width: min(22rem, calc(100vw - 2rem));
    padding: 0.9rem;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 9px;
    box-shadow: 0 8px 24px rgb(0 0 0 / 40%);
    font-size: 0.88rem;
  }
  p {
    margin: 0 0 0.7rem;
    line-height: 1.45;
  }
  .actions {
    display: flex;
    gap: 0.5rem;
    justify-content: flex-end;
  }
  .error {
    margin: 0.7rem 0 0;
    color: var(--danger);
  }
</style>
