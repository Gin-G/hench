<script>
  // Add or edit a debt at a lender that isn't linked: the mortgage, a student
  // loan. `start` holds what is known already, from its detected payment or
  // from the debt being edited.
  import { untrack } from "svelte";
  import { api, fmtMoney } from "./api.js";

  let { start, streams = [], onSaved, onCancel } = $props();

  const KINDS = [
    ["mortgage", "Mortgage"],
    ["auto_loan", "Car loan"],
    ["student_loan", "Student loan"],
    ["personal_loan", "Personal loan"],
    ["other", "Other"],
  ];
  const first = untrack(() => start); // the form is made anew for each debt
  const id = first.id ?? null;
  const was = first.value != null ? String(first.value) : "";
  let name = $state(first.name ?? "");
  let category = $state(first.category ?? "other");
  let value = $state(was);
  let asOf = $state(new Date().toLocaleDateString("en-CA"));
  let apr = $state(first.apr != null ? String(Number(first.apr)) : "");
  let streamId = $state(first.stream_id ?? "");
  let removing = $state(false);
  let busy = $state(false);
  let error = $state(null);

  async function run(work) {
    busy = true;
    error = null;
    try {
      await work();
      await onSaved();
    } catch (e) {
      error = e.message;
    } finally {
      busy = false;
    }
  }

  function save(e) {
    e.preventDefault();
    const body = {
      name,
      category,
      apr: apr === "" || apr == null ? null : String(apr),
      stream_id: streamId || null,
    };
    // Only a new balance is recorded with its date.
    if (id == null || String(value) !== was) Object.assign(body, { value: String(value), as_of: asOf || null });
    run(() => (id == null ? api.createHolding({ ...body, kind: "debt" }) : api.updateHolding(id, body)));
  }
</script>

<form onsubmit={save}>
  <label>
    Name
    <input bind:value={name} required placeholder="Mortgage" />
  </label>
  <label>
    Type
    <select bind:value={category}>
      {#each KINDS as [k, label]}<option value={k}>{label}</option>{/each}
    </select>
  </label>
  <label>
    Left to pay
    <input type="number" min="0" step="0.01" bind:value required />
  </label>
  <label>
    As of
    <input type="date" bind:value={asOf} />
  </label>
  <label>
    Rate %
    <input type="number" min="0" max="100" step="0.001" bind:value={apr} placeholder="unknown" />
  </label>
  <label>
    Paid by
    <select bind:value={streamId}>
      <option value="">No detected payment</option>
      {#each streams as s (s.stream_id)}
        <option value={s.stream_id}>{s.name}{s.payment != null ? ` (${fmtMoney(s.payment)})` : ""}</option>
      {/each}
    </select>
  </label>
  <span class="buttons">
    <button type="submit" class="primary" disabled={busy}>{busy ? "Saving…" : id == null ? "Add debt" : "Save"}</button>
    <button type="button" onclick={onCancel} disabled={busy}>Cancel</button>
    {#if id != null}
      {#if removing}
        <button type="button" class="danger" disabled={busy} onclick={() => run(() => api.deleteHolding(id))}>Yes, remove it and its history</button>
      {:else}
        <button type="button" onclick={() => (removing = true)}>Remove…</button>
      {/if}
    {/if}
  </span>
  <p>
    The balance is on your latest statement or the lender's site. It doesn't go down by itself, so update it now and then;
    older ones are kept for the Net worth chart. If its payment isn't in the list, add it under Your bills with its balance instead.
  </p>
  {#if error}<p class="error" role="alert">{error}</p>{/if}
</form>

<style>
  form {
    display: flex;
    flex-wrap: wrap;
    gap: 0.7rem 1rem;
    align-items: end;
    margin: 0.8rem 0;
    padding: 0.8rem;
    border: 1px solid var(--accent-dim);
    border-radius: 9px;
    background: var(--panel-2);
  }
  label {
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
    color: var(--muted);
    font-size: 0.82rem;
    max-width: 100%;
  }
  input[type="number"] {
    width: 9rem;
  }
  select {
    max-width: 18rem;
  }
  .buttons {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
  }
  p {
    flex-basis: 100%;
    margin: 0;
    color: var(--muted);
    font-size: 0.82rem;
  }
  p.error {
    color: var(--danger);
  }
</style>
