<script>
  // Rules that file everything from a merchant under one category, and the
  // offer to make one from a correction just made by hand.
  import { api } from "./api.js";
  import CategoryOptions from "./CategoryOptions.svelte";

  let { categories = [], offer = null, onChange = () => {}, onOfferDone = () => {} } = $props();

  let open = $state(false);
  let rules = $state(null);
  let draft = $state(null); // { pattern, label }
  let found = $state(null); // what the draft would file
  let busy = $state(false);
  let error = $state(null);
  let done = $state(null);

  const picked = $derived(categories.flatMap((g) => g.items).find((i) => i.label === draft?.label));
  const ready = $derived((draft?.pattern.trim().length ?? 0) > 1 && !!picked);
  const body = () => ({
    pattern: draft.pattern,
    category_primary: picked.category_primary,
    category_detailed: picked.category_detailed,
  });

  async function run(work) {
    busy = true;
    error = done = null;
    try {
      await work();
    } catch (e) {
      error = e.message;
    } finally {
      busy = false;
    }
  }

  function toggle() {
    open = !open;
    if (open && !rules) run(async () => (rules = await api.rules()));
  }

  $effect(() => {
    if (offer) draft = { ...offer };
  });

  // Say what the rule would catch before it is made.
  let asked = 0;
  $effect(() => {
    const mine = ++asked;
    found = null;
    if (!ready) return;
    const rule = body();
    const timer = setTimeout(async () => {
      try {
        const got = await api.ruleMatches(rule);
        if (mine === asked) found = got;
      } catch (e) {
        if (mine === asked) error = e.message;
      }
    }, 300);
    return () => clearTimeout(timer);
  });

  function close() {
    draft = null;
    onOfferDone();
  }

  const changedText = (n) => `${n.toLocaleString()} ${n === 1 ? "transaction" : "transactions"} changed.`;

  const save = () =>
    run(async () => {
      const r = await api.createRule(body());
      rules = r.rules;
      close();
      done = `Rule saved. ${changedText(r.changed)}`;
      onChange();
    });

  const remove = (rule) =>
    run(async () => {
      const r = await api.deleteRule(rule.id);
      rules = r.rules;
      done = `Rule removed. ${changedText(r.changed)}`;
      onChange();
    });
</script>

<div class="rules">
  <div class="line">
    <button class="link" onclick={toggle} aria-expanded={open}>{open ? "▾" : "▸"} Category rules</button>
    {#if done}<span class="done" role="status">{done}</span>{/if}
  </div>

  {#if draft}
    <form class="draft" onsubmit={(e) => { e.preventDefault(); save(); }}>
      <span>{offer ? "Do this every time?" : "New rule:"} File anything with</span>
      <input aria-label="Text to look for" bind:value={draft.pattern} maxlength="200" placeholder="merchant name" />
      <span>under</span>
      <select aria-label="Category for the rule" bind:value={draft.label}>
        <CategoryOptions groups={categories} />
      </select>
      <button class="primary" disabled={busy || !ready}>{busy ? "Saving…" : "Save rule"}</button>
      <button type="button" onclick={close} disabled={busy}>No thanks</button>
      {#if found}
        <small>
          {#if found.total}
            Matches {found.total.toLocaleString()} so far: {found.names.join(", ")}{found.names.length > 7 ? "…" : ""}.
            {#if found.corrected}{found.corrected} you set by hand will stay as {found.corrected === 1 ? "it is" : "they are"}.{/if}
          {:else}
            Nothing matches yet; it will apply to new transactions.
          {/if}
        </small>
      {/if}
    </form>
  {/if}

  {#if open && rules}
    <p class="note">Rules apply to past and new transactions. The first match from the top wins, and a category you set by hand always stays.</p>
    <ul>
      {#each rules as r (r.id)}
        <li>
          <span><strong>{r.pattern}</strong>{r.match_type === "regex" ? " (pattern)" : ""} → {r.category_label}{r.enabled ? "" : " (off)"}</span>
          <small>{r.count.toLocaleString()} filed</small>
          <button onclick={() => remove(r)} disabled={busy} aria-label="Remove the rule for {r.pattern}">Remove</button>
        </li>
      {:else}
        <li>No rules yet.</li>
      {/each}
    </ul>
    {#if !draft}<button onclick={() => (draft = { pattern: "", label: "Groceries" })}>Add a rule</button>{/if}
  {/if}
  {#if error}<p class="error" role="alert">{error}</p>{/if}
</div>

<style>
  .rules {
    margin-bottom: 0.75rem;
    font-size: 0.9rem;
  }
  .line {
    display: flex;
    gap: 1rem;
    align-items: center;
  }
  .link {
    background: none;
    border: none;
    padding: 0.2rem 0;
    color: var(--muted);
  }
  .done {
    color: var(--accent);
  }
  .draft {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
    align-items: center;
    margin: 0.4rem 0;
    padding: 0.7rem;
    border: 1px solid var(--accent-dim);
    border-radius: 9px;
    background: var(--panel-2);
  }
  .draft small {
    flex-basis: 100%;
  }
  small,
  .note {
    color: var(--muted);
  }
  ul {
    list-style: none;
    margin: 0 0 0.6rem;
    padding: 0;
  }
  li {
    display: flex;
    gap: 0.8rem;
    align-items: center;
    padding: 0.3rem 0;
  }
  li > span {
    flex: 1;
    overflow-wrap: anywhere;
  }
  .error {
    color: var(--danger);
  }
</style>
