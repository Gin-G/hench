<script>
  // The upcoming timeline as a ledger: every payment, paycheck and transfer
  // in, with the balance of each account it touches before and after it.
  import { api, fmtMoney, fmtDate, relative } from "./api.js";

  let { ledger, accounts = [], days = $bindable(30), horizons = [14, 30, 60, 90], onAct } = $props();

  let books = $derived(Object.fromEntries((ledger?.accounts ?? []).map((a) => [a.key, a])));

  // Where a payment can be drawn from, besides checking (the default): other
  // bank accounts, and for a bill, a credit card it is charged to.
  function payFromOptions(p) {
    return accounts.filter(
      (a) =>
        (a.type === "depository" && a.subtype !== "checking") ||
        (p.source === "bill" && a.type === "credit") ||
        a.account_id === p.pay_from_account_id
    );
  }

  function accountName(a) {
    const name = a.nickname || a.name || a.official_name || "Account";
    return a.nickname || !a.mask ? name : `${name} ••${a.mask}`;
  }

  function setPayFrom(p, value) {
    const id = value || null;
    onAct(() =>
      p.source === "bill"
        ? api.updateBill(p.ref_id, { pay_from_account_id: id })
        : api.setAccountPayFrom(p.ref_id, id)
    );
  }

  // Bank accounts, cards and loans that can be in or out of the plan.
  let planAccounts = $derived(
    accounts.filter((a) => ["depository", "credit", "loan"].includes(a.type))
  );
  let leftOut = $derived(planAccounts.filter((a) => a.in_plan === false));

  function setInPlan(a, inPlan) {
    onAct(() => api.updateAccount(a.account_id, { in_plan: inPlan }));
  }

  // Savings accounts can take a set amount every payday on top of their bills;
  // what has built up is kept back from those bills.
  let savingsBooks = $derived(
    (ledger?.accounts ?? []).filter((a) => a.kind === "cash" && a.key !== "checking")
  );

  let nextPayday = $derived(ledger?.paychecks?.[0]?.date ?? ledger?.start);

  function saveSavings(ev, a) {
    ev.preventDefault();
    const form = new FormData(ev.currentTarget);
    const changes = {};
    const per = String(form.get("per") || "0");
    const reserved = String(form.get("reserved") || "0");
    if (Number(per) !== Number(a.save_per_paycheck ?? 0)) changes.save_per_paycheck = per;
    if (Number(reserved) !== Number(a.reserved)) changes.reserved = reserved;
    const since = form.get("direct") ? String(form.get("since") || "") || nextPayday : null;
    if (since !== (a.save_deposit_since ?? null)) changes.save_deposit_since = since;
    if (Object.keys(changes).length) onAct(() => api.updateAccount(a.key, changes));
  }

  // A card or loan payment's amount can be set from its row, to plan with,
  // for that one payment only: the months around it keep their own, and one
  // with none chosen goes at the last amount paid (or autopay). Whether it
  // was paid still comes from the synced transactions. Index of the row
  // being edited, and the draft amount.
  let choosing = $state(null);
  let choice = $state("");
  const canChoose = (p) => p?.editable && !p.paid;

  function startChoose(p, i) {
    choosing = i;
    // A card's amount shown is what is left after a partial payment; the
    // figure set is for the whole month.
    const total = Number(p.amount ?? 0) + Number(p.paid_amount ?? 0);
    choice = p.amount != null ? total.toFixed(2) : "";
  }

  function saveChoice(p, value) {
    choosing = null;
    const amount = value === "" || value == null ? null : String(value);
    onAct(() => api.setPaymentPlan(p.source, p.ref_id, p.due_date, amount));
  }

  // A detected payment and a linked card's own payment that look like the
  // same money: keep one (hiding the other) or both.
  function keepThis(p) {
    onAct(() =>
      p.source === "card"
        ? api.updateStream(p.duplicate_ref_id, { hidden: true })
        : api.updateAccount(p.duplicate_ref_id, { payment_hidden: true })
    );
  }

  function keepBoth(p) {
    const streamId = p.source === "recurring" ? p.ref_id : p.duplicate_ref_id;
    onAct(() => api.updateStream(streamId, { not_duplicate: true }));
  }

  const isDebt = (key) => books[key]?.kind === "debt";
  const neg = (key, bal) => bal != null && !isDebt(key) && Number(bal) < 0;
  const same = (a, b) => a != null && b != null && Number(a) === Number(b);
</script>

<section class="panel">
  <div class="head">
    <h2>Upcoming</h2>
    <select bind:value={days} aria-label="Horizon">
      {#each horizons as h}<option value={h}>Next {h} days</option>{/each}
    </select>
  </div>

  {#if ledger}
    <div class="books">
      {#each ledger.accounts.filter((a) => a.kind === "cash") as a (a.key)}
        <div class="book" class:short={Number(a.low_point) < 0}>
          <span class="bname">{a.name}</span>
          <span>{fmtMoney(a.start_balance)} → <strong>{fmtMoney(a.end_balance)}</strong></span>
          <span class="muted">
            low {fmtMoney(a.low_point)}{#if a.low_point_date !== ledger.start}, {fmtDate(a.low_point_date)}{/if}
          </span>
          {#if Number(a.reserved) > 0}<span class="muted">{fmtMoney(a.reserved)} set aside</span>{/if}
        </div>
      {/each}
    </div>
  {/if}

  {#if savingsBooks.length}
    <details class="inplan">
      <summary>
        Extra savings
        {#each savingsBooks.filter((a) => a.save_per_paycheck) as a (a.key)}
          <span class="muted">· {fmtMoney(a.save_per_paycheck)} per paycheck to {a.name}{#if a.save_deposit_since}, by direct deposit{#if a.save_deposit_since > ledger.start}&nbsp;from {fmtDate(a.save_deposit_since)}{/if}{/if}</span>
        {/each}
      </summary>
      <p class="muted">
        Moved from checking every payday, on top of what the bills paid from
        the account need. What builds up is kept back from those bills and from
        extra debt payments. With direct deposit, payroll sends it there
        itself: it skips checking, and your checking paychecks are planned
        that much smaller from the first split one. If you spend some, correct "set aside so far".
      </p>
      {#each savingsBooks as a (a.key)}
        {#key `${a.save_per_paycheck}-${a.reserved}-${a.save_deposit_since}`}
          <form class="save" onsubmit={(ev) => saveSavings(ev, a)}>
            <strong>{a.name}</strong>
            <label>Per paycheck <input name="per" type="number" min="0" step="0.01" value={a.save_per_paycheck ?? ""} placeholder="0" /></label>
            <label>Set aside so far <input name="reserved" type="number" min="0" step="0.01" value={a.reserved} /></label>
            <label class="direct"><input name="direct" type="checkbox" checked={!!a.save_deposit_since} /> Direct deposit</label>
            <label class="since">First split paycheck <input name="since" type="date" value={a.save_deposit_since ?? nextPayday} /></label>
            <button type="submit" class="small primary">Save</button>
          </form>
        {/key}
      {/each}
    </details>
  {/if}

  {#if planAccounts.length}
    <details class="inplan">
      <summary>
        Accounts in the plan
        {#if leftOut.length}
          <span class="muted">· leaving out {leftOut.map(accountName).join(", ")}</span>
        {/if}
      </summary>
      <p class="muted">
        An account left out stays linked and in cash flow, but its balance, the
        money landing in it and anything it pays are not counted here.
      </p>
      <ul>
        {#each planAccounts as a (a.account_id)}
          <li>
            <label>
              <input
                type="checkbox"
                checked={a.in_plan !== false}
                onchange={(ev) => setInPlan(a, ev.currentTarget.checked)}
              />
              {accountName(a)}
              <span class="muted">{a.institution_name ?? ""} · {a.subtype ?? a.type}</span>
            </label>
          </li>
        {/each}
      </ul>
    </details>
  {/if}

  {#if ledger && !ledger.entries.length}
    <p class="empty">Nothing due in the next {days} days.</p>
  {/if}
  <div class="scroll">
    <table>
      <thead>
        <tr>
          <th>Date</th>
          <th class="grow">Item</th>
          <th class="num">Amount</th>
          <th>From · before → after</th>
          <th>Paid to · before → after</th>
          <th></th>
        </tr>
      </thead>
      <tbody>
        {#each ledger?.entries ?? [] as e, i (`${e.kind}-${e.payment?.source ?? ""}-${e.payment?.ref_id ?? e.inflow?.stream_id ?? e.name}-${e.date}-${i}`)}
          {@const p = e.payment}
          <tr class:payday={e.kind === "paycheck"} class:inflow={e.kind === "paycheck" || e.kind === "transfer"} class:earmark={e.kind === "earmark" || e.kind === "save"} class:overdue={p?.overdue} class:paid={p?.paid} class:dup={p?.duplicate_ref_id}>
            <td class="when">
              <span>{fmtDate(e.date)}</span>
              <span class="rel">{p?.paid ? "paid" : relative(e.date)}</span>
            </td>
            <td class="item">
              <span class="name">{e.kind === "paycheck" ? "💵 " : e.kind === "transfer" ? "↘ " : e.kind === "earmark" || e.kind === "save" ? "↪ " : ""}{e.name}</span>
              <span class="tags">
                {#if e.kind === "paycheck"}<span class="tag">paycheck</span>{/if}
                {#if e.kind === "transfer"}<span class="tag" title="Detected by Plaid from past transfers">transfer in</span>{/if}
                {#if e.kind === "earmark"}<span class="tag earmark-tag" title="Set aside from checking on this payday and moved across before the bill is due. Only what that account cannot already cover.">earmarked · move to {e.to_name}</span>{/if}
                {#if e.kind === "save"}<span class="tag earmark-tag" title="On top of what the bills paid from that account need, and kept back from them.">savings · {e.from_key ? "move" : "direct deposit"} to {e.to_name}</span>{/if}
                {#if p?.synced_from}<span class="tag synced" title="Read from the biller's site">portal</span>{/if}
                {#if p?.source === "card"}<span class="tag">card</span>{/if}
                {#if p?.source === "recurring"}<span class="tag" title="Detected by Plaid from past payments">detected</span>{/if}
                {#if p?.autopay}<span class="tag">autopay</span>{/if}
                {#if p?.duplicate_ref_id}
                  <span
                    class="tag dup-tag"
                    title={p.source === "recurring"
                      ? `Its past payments from checking match payments ${p.duplicate_name} received, so it may be the same money counted twice.`
                      : `A detected payment from checking, ${p.duplicate_name}, matches this card's past payments, so it may be the same money counted twice.`}
                  >possible duplicate of {p.duplicate_name}</span>
                  <button class="small" title="Keep this row and hide {p.duplicate_name}" onclick={() => keepThis(p)}>Keep this</button>
                  <button class="small ghost" title="Both are real payments; stop flagging them" onclick={() => keepBoth(p)}>Keep both</button>
                {/if}
                {#if p?.pays_account_id}<span class="tag" title="Kept in place of the card's own payment row">pays {books[p.pays_account_id]?.name ?? "card"}</span>{/if}
                {#if p && p.source !== "recurring" && accounts.length}
                  <select
                    class="payfrom"
                    class:set={p.pay_from_account_id}
                    title="Which account this is paid from"
                    value={p.pay_from_account_id ?? ""}
                    onchange={(ev) => setPayFrom(p, ev.currentTarget.value)}
                  >
                    <option value="">from checking</option>
                    {#each payFromOptions(p) as a (a.account_id)}
                      <option value={a.account_id}>{a.type === "credit" ? "on" : "from"} {accountName(a)}</option>
                    {/each}
                  </select>
                {/if}
                {#if p?.statement_balance != null && Number(p.statement_balance) > 0}
                  <span class="hint">statement {fmtMoney(p.statement_balance)}</span>
                {/if}
                {#if p?.paid_amount != null}
                  <span class="hint paidnote">
                    paid {fmtMoney(p.paid_amount)}{#if p.paid_date}&nbsp;· {fmtDate(p.paid_date)}{/if}{#if p.statement_balance != null && Number(p.paid_amount) >= Number(p.statement_balance)}, statement paid in full{/if}
                  </span>
                {/if}
              </span>
            </td>
            <td class="num amt" class:in={e.kind === "paycheck" || e.kind === "transfer" || (e.kind === "save" && !e.from_key)}>
              {#if canChoose(p) && choosing === i}
                <form class="choose" onsubmit={(ev) => { ev.preventDefault(); saveChoice(p, choice); }}>
                  <input type="number" step="0.01" min="0" bind:value={choice} aria-label="Amount to plan with" />
                  <span class="quick">
                    {#if p.amount_basis === "planned"}
                      <button type="button" class="small ghost" title="Back to the {p.autopay ? 'autopay' : 'last amount paid'} for this payment" onclick={() => saveChoice(p, null)}>Reset</button>
                    {/if}
                    <button type="button" class="small" onclick={() => (choosing = null)}>Cancel</button>
                    <button type="submit" class="small primary">Save</button>
                  </span>
                </form>
              {:else if canChoose(p)}
                <button class="pick" title="Set the amount for this payment only" onclick={() => startChoose(p, i)}>
                  {e.amount != null ? fmtMoney(e.amount) : "varies"} ✎
                </button>
              {:else if e.amount != null}{e.kind === "paycheck" || e.kind === "transfer" || (e.kind === "save" && !e.from_key) ? "+" : ""}{fmtMoney(e.amount)}{:else}varies{/if}
              {#if p?.amount_basis && choosing !== i}<span class="basis">{({ minimum: "min", autopay: "autopay", statement: "full statement", last: "last paid", planned: "planned", average: "avg" })[p.amount_basis]}</span>{/if}
              {#if e.kind === "paycheck" || e.kind === "transfer" || p?.estimated}<span class="basis" title="Projected, not stated">est.</span>{/if}
            </td>
            <td class="acct">
              {#if e.from_key}
                <span class="aname">{e.from_name}{#if isDebt(e.from_key)} <span class="basis">charged</span>{/if}</span>
                {#if e.from_balance != null}
                  <span class="bal">
                    {#if isDebt(e.from_key)}owe&nbsp;{/if}<span class="before">{fmtMoney(e.from_before)}</span>
                    {#if same(e.from_before, e.from_balance)}
                      <span class="basis">no change</span>
                    {:else}
                      → <strong class:neg={neg(e.from_key, e.from_balance)}>{fmtMoney(e.from_balance)}</strong>
                    {/if}
                  </span>
                {/if}
              {/if}
            </td>
            <td class="acct">
              {#if e.to_key}
                <span class="aname">{e.to_name}</span>
                {#if e.to_balance != null}
                  <span class="bal">
                    {#if isDebt(e.to_key)}owe&nbsp;{/if}<span class="before">{fmtMoney(e.to_before)}</span>
                    {#if same(e.to_before, e.to_balance)}
                      <span class="basis">no change</span>
                    {:else}
                      → <strong>{fmtMoney(e.to_balance)}</strong>
                    {/if}
                  </span>
                {/if}
              {/if}
            </td>
            <td class="act">
              {#if p?.source === "bill" && !p.autopay && !p.synced_from}
                <button class="small" onclick={() => onAct(() => api.markBillPaid(p.ref_id))}>Paid</button>
              {:else if p?.source === "recurring" || e.kind === "transfer"}
                <button
                  class="small ghost"
                  title="Stop counting this detected {e.kind === 'transfer' ? 'transfer' : 'payment'}"
                  onclick={() => onAct(() => api.setStreamHidden(p?.ref_id ?? e.inflow.stream_id, true))}
                >
                  Hide
                </button>
              {/if}
            </td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
</section>

<style>
  .pick {
    background: none;
    border: 0;
    padding: 0;
    font: inherit;
    color: inherit;
    cursor: pointer;
    border-bottom: 1px dashed currentColor;
  }
  .choose {
    display: flex;
    flex-direction: column;
    align-items: flex-end;
    gap: 0.3rem;
  }
  .choose input {
    width: 7.5rem;
    text-align: right;
  }
  .choose .quick {
    display: flex;
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: 0.25rem;
  }
  .panel {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 1rem;
    min-width: 0;
    margin-bottom: 1rem;
  }
  .head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 0.6rem;
  }
  h2 {
    font-size: 1rem;
    margin: 0;
  }
  .books {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
    margin-bottom: 0.8rem;
  }
  .book {
    display: flex;
    flex-direction: column;
    gap: 0.1rem;
    padding: 0.45rem 0.7rem;
    border: 1px solid var(--border);
    border-radius: 8px;
    font-size: 0.82rem;
    font-variant-numeric: tabular-nums;
  }
  .book.short {
    border-color: var(--danger);
  }
  .book.short .muted {
    color: var(--danger);
  }
  .bname {
    font-weight: 600;
  }
  .scroll {
    overflow-x: auto;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.9rem;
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
    vertical-align: middle;
  }
  /* The text column takes the spare width on a wide screen, so the figures
     stay together instead of spreading across it. */
  th.grow {
    width: 100%;
  }
  td.acct,
  td.when {
    white-space: nowrap;
  }
  tr.paid {
    opacity: 0.5;
  }
  tr.overdue .when,
  tr.overdue .rel {
    color: var(--danger);
  }
  tr.payday td {
    background: var(--gold-dim);
  }
  tr.payday .name {
    color: var(--gold);
  }
  .amt.in {
    color: var(--accent);
  }
  .when > span,
  .acct > span {
    display: block;
    white-space: nowrap;
  }
  .rel,
  .aname {
    color: var(--muted);
    font-size: 0.76rem;
  }
  .bal {
    font-variant-numeric: tabular-nums;
  }
  .inplan {
    margin-bottom: 0.8rem;
    font-size: 0.85rem;
  }
  .inplan summary {
    cursor: pointer;
    color: var(--text);
  }
  .inplan p {
    margin: 0.4rem 0;
    font-size: 0.8rem;
  }
  .inplan ul {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(min(100%, 300px), 1fr));
    gap: 0.2rem 1rem;
  }
  .inplan label {
    display: flex;
    gap: 0.45rem;
    align-items: baseline;
    cursor: pointer;
  }
  .save {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.4rem 1rem;
    margin: 0.4rem 0;
  }
  .save input {
    width: 7rem;
    text-align: right;
  }
  .save input[type="checkbox"] {
    width: auto;
  }
  .save input[type="date"] {
    width: auto;
  }
  .save:not(:has(input[name="direct"]:checked)) .since {
    display: none;
  }
  .paidnote {
    color: var(--accent);
  }
  tr.earmark td {
    background: color-mix(in srgb, var(--accent) 6%, transparent);
  }
  tr.dup td {
    background: color-mix(in srgb, var(--warn) 8%, transparent);
  }
  .tag.dup-tag {
    color: var(--warn);
    border-color: var(--warn);
  }
  .tag.earmark-tag {
    color: var(--accent);
    border-color: var(--accent-dim);
  }
  /* Before is context, after is the figure that matters. */
  .bal .before {
    color: var(--muted);
  }
  .bal strong.neg {
    color: var(--danger);
  }
  .name {
    overflow-wrap: break-word;
  }
  .tags {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 0.3rem;
    margin-left: 0.4rem;
  }
  .tag {
    font-size: 0.7rem;
    color: var(--muted);
    border: 1px solid var(--border);
    border-radius: 4px;
    padding: 0 0.3rem;
  }
  .tag.synced {
    color: var(--accent);
    border-color: var(--accent-dim);
  }
  .hint {
    color: var(--muted);
    font-size: 0.78rem;
  }
  select.payfrom {
    font-size: 0.7rem;
    color: var(--muted);
    background: transparent;
    border: 1px solid var(--border);
    border-radius: 4px;
    padding: 0 0.2rem;
    max-width: 12rem;
  }
  select.payfrom.set {
    color: var(--text);
  }
  .num {
    text-align: right;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .basis {
    color: var(--muted);
    font-size: 0.72rem;
    margin-left: 0.2rem;
  }
  .act {
    text-align: right;
  }
  button.small {
    padding: 0.2rem 0.55rem;
    font-size: 0.8rem;
  }
  button.ghost {
    background: transparent;
    color: var(--muted);
  }
  button.ghost:hover {
    color: var(--text);
  }
  .muted {
    color: var(--muted);
  }
  .empty {
    color: var(--muted);
    font-size: 0.9rem;
  }
</style>
