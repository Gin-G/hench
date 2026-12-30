<script>
  // Every balance month by month if the plan is followed, as lines or stacked, and
  // a table to try other payments and spending in. The projection is
  // services/roadmap.py; nothing tried here is saved.
  import * as echarts from "echarts";
  import { api, fmtMoney, fmtDate } from "./api.js";

  let { reloadKey = 0 } = $props();

  // In a fixed order, so neighbors in the stack stay apart for color-blind
  // readers. A ninth debt and beyond share the gray.
  const HUES = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"];
  const OTHER = "#6b7b84";
  const VIEWS = [
    ["cards", "Cards"],
    ["loans", "Loans"],
    ["all", "All debt and savings"],
  ];

  let view = $state("cards");
  let stacked = $state(false);
  let months = $state(24);
  let once = $state("");
  let extra = $state("");
  let roll = $state(true);
  // What-ifs by debt: a number, or missing for the plan's own.
  let payments = $state({});
  let spending = $state({});
  let data = $state(null);
  let error = $state(null);
  let el = $state();
  let chart;
  let asked = 0;

  const amount = (v) => Math.min(Math.max(Number(v) || 0, 0), 1_000_000);
  const typed = (map) =>
    Object.fromEntries(Object.entries(map).filter(([, v]) => v != null && v !== "").map(([k, v]) => [k, amount(v)]));

  async function load(body) {
    const mine = ++asked;
    error = null;
    try {
      const got = await api.roadmap(body);
      // A slower, older answer must not replace a newer one.
      if (mine === asked) data = got;
    } catch (e) {
      if (mine === asked) error = String(e);
    }
  }

  $effect(() => {
    reloadKey; // re-fetch after a sync or a bank link
    const body = {
      months,
      once: amount(once),
      extra: amount(extra),
      roll,
      payments: typed(payments),
      charges: typed(spending),
    };
    const timer = setTimeout(() => load(body), 250);
    return () => clearTimeout(timer);
  });

  const nums = (line) => line.map(Number);
  const sum = (lines) => (data ? data.dates.map((_, i) => lines.reduce((s, l) => s + Number(l[i]), 0)) : []);
  const inGroup = (g) => (data ? data.debts.filter((d) => d.group === g) : []);
  const cards = $derived(inGroup("cards"));
  const loans = $derived(inGroup("loans"));
  const colors = $derived(
    Object.fromEntries([cards, loans].flatMap((g) => g.map((d, i) => [d.ref_id, HUES[i] ?? OTHER])))
  );
  const owed = $derived(sum((data?.debts ?? []).map((d) => d.balances)));
  const planOwed = $derived(data ? sum([data.plan_cards, data.plan_loans]) : []);
  const saved = $derived(sum((data?.savings ?? []).map((s) => s.balances)));
  const trying = $derived(
    amount(once) > 0 || amount(extra) > 0 || Object.keys(typed(payments)).length > 0 || Object.keys(typed(spending)).length > 0
  );

  const clearIndex = (line) => {
    if (!line.length || line.at(-1) > 0.005) return -1;
    const last = line.findLastIndex((v) => v > 0.005);
    return last + 1;
  };
  const clearAt = $derived(clearIndex(owed));
  const planClearAt = $derived(clearIndex(planOwed));

  const planPayment = (d) => Number(d.payment ?? 0);
  const payment = (d) => typed(payments)[d.ref_id] ?? (d.pays_in_full ? charge(d) : planPayment(d));
  const charge = (d) => typed(spending)[d.ref_id] ?? Number(d.monthly_charges);
  const monthly = $derived((data?.debts ?? []).reduce((s, d) => s + payment(d), 0) + amount(extra));
  const planMonthly = $derived((data?.debts ?? []).reduce((s, d) => s + planPayment(d), 0));

  // Where a month's money goes. A what-if moves the debt part from next month
  // on; what is sent just once is not a monthly amount.
  const split = $derived.by(() => {
    const m = data?.month;
    if (!m) return null;
    const more = monthly - planMonthly;
    const parts = [
      ["Bills", Number(m.bills), HUES[0]],
      ["Debt, mortgage included", Number(m.debt) + more, HUES[1]],
      ["Savings", Number(m.savings), HUES[2]],
      ["Everyday spending", Number(m.everyday), HUES[3]],
    ].map(([name, value, color]) => ({ name, value: Math.max(value, 0), color }));
    return { income: Number(m.income), parts, left: Number(m.left) - more, planLeft: Number(m.left) };
  });
  const share = (v) => (split.income > 0 ? Math.min(Math.max(v / Math.max(split.income, split.income - split.left), 0), 1) * 100 : 0);

  const hasTypical = $derived(cards.some((d) => d.typical_payment != null || d.typical_charges != null));
  const noPayment = $derived((data?.debts ?? []).filter((d) => d.payment == null && Number(d.balances[0]) > 0));
  const noRate = $derived((data?.debts ?? []).filter((d) => d.rate == null));
  const monthOf = (d) => fmtDate(d, { month: "short", year: "numeric" });
  const labels = $derived(data ? data.dates.map((d, i) => (i ? monthOf(d) : "Now")) : []);
  const whole = (v) => (v < 0 ? "-$" : "$") + Math.round(Math.abs(v)).toLocaleString("en-US");
  const pct = (v) => `${Number(v).toFixed(2)}%`;
  const last = $derived(labels.at(-1));

  function useTypical(list) {
    for (const d of list) {
      if (d.typical_payment != null) payments[d.ref_id] = Number(d.typical_payment);
      if (d.typical_charges != null) spending[d.ref_id] = Number(d.typical_charges);
    }
  }

  function reset() {
    payments = {};
    spending = {};
    once = "";
    extra = "";
  }

  function token(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function render() {
    if (!chart || !data) return;
    const line = (name, values, color, type = "solid") => ({
      name,
      type: "line",
      data: values,
      symbol: "none",
      z: 5,
      lineStyle: { width: 2, color, type },
      itemStyle: { color },
    });
    const area = (name, values, color) => ({
      name,
      type: "line",
      stack: "owed",
      data: values,
      symbol: "none",
      // The panel-colored line is the gap between one band and the next.
      lineStyle: { width: 2, color: token("--panel") },
      itemStyle: { color },
      areaStyle: { color, opacity: 0.85 },
    });
    const debt = stacked ? area : line;
    const series = [];
    if (view === "all") {
      series.push(debt("Loans", sum(loans.map((d) => d.balances)), HUES[1]));
      series.push(debt("Cards", sum(cards.map((d) => d.balances)), HUES[0]));
    } else {
      const group = view === "cards" ? cards : loans;
      for (const d of group.slice(0, HUES.length)) series.push(debt(d.name, nums(d.balances), colors[d.ref_id]));
      const rest = group.slice(HUES.length);
      if (rest.length) series.push(debt("Other", sum(rest.map((d) => d.balances)), OTHER));
    }
    if (view === "all" && data.savings.length) series.push(line("Savings", saved, HUES[2]));
    // The plan's total only compares with the top of a stack.
    if (trying && stacked) {
      const was = view === "all" ? planOwed : nums(view === "cards" ? data.plan_cards : data.plan_loans);
      series.push(line("Current plan", was, token("--text"), "dashed"));
    }
    chart.setOption(
      {
        backgroundColor: "transparent",
        animationDuration: 300,
        grid: { left: 70, right: 24, top: 56, bottom: 30 },
        legend: { top: 0, left: 0, icon: "roundRect", itemHeight: 10, itemWidth: 14, textStyle: { color: token("--text") } },
        tooltip: {
          trigger: "axis",
          order: stacked ? "seriesDesc" : "valueDesc",
          backgroundColor: token("--panel-2"),
          borderColor: token("--border"),
          textStyle: { color: token("--text") },
          valueFormatter: (v) => fmtMoney(v),
        },
        xAxis: {
          type: "category",
          boundaryGap: false,
          data: labels,
          axisLine: { lineStyle: { color: token("--border") } },
          axisTick: { show: false },
          axisLabel: { color: token("--muted"), hideOverlap: true },
        },
        yAxis: {
          type: "value",
          min: 0,
          axisLabel: { color: token("--muted"), formatter: whole },
          splitLine: { lineStyle: { color: token("--border") } },
        },
        series,
      },
      true
    );
  }

  $effect(() => {
    if (!el) return;
    chart = echarts.init(el, null, { renderer: "canvas" });
    const watch = new ResizeObserver(() => chart?.resize());
    watch.observe(el);
    return () => {
      watch.disconnect();
      chart.dispose();
      chart = null;
    };
  });
  $effect(() => {
    el;
    render();
  });
</script>

{#snippet versus(now, was, better)}
  {#if trying && Math.abs(now - was) >= 1}
    <span class:good={better === "less" ? now < was : now > was} class:bad={better === "less" ? now > was : now < was}>
      {whole(Math.abs(now - was))} {now > was ? "more" : "less"} than the plan
    </span>
  {/if}
{/snippet}

{#snippet rows(title, list)}
  <tr class="group"><th colspan="7" scope="colgroup">{title}</th></tr>
  {#each list as d (d.ref_id)}
    {@const end = Number(d.balances.at(-1))}
    {@const growing = !d.clear_on && end > Number(d.balances[0])}
    <tr>
      <td class="who"><span class="swatch" style:background={colors[d.ref_id]}></span>{d.name}</td>
      <td class="num">
        {d.rate != null ? pct(d.rate) : "—"}
        {#if d.promo_ends_on}<span class="sub">{d.base_rate != null ? `${pct(d.base_rate)} after` : "until"} {fmtDate(d.promo_ends_on, { month: "short", day: "numeric", year: "numeric" })}</span>{/if}
      </td>
      <td class="num">{fmtMoney(d.balances[0])}</td>
      <td class="num">
        <input
          type="number" min="0" step="10" aria-label="Monthly payment on {d.name}"
          class:changed={typed(payments)[d.ref_id] != null}
          placeholder={d.pays_in_full ? "in full" : planPayment(d).toFixed(2)}
          bind:value={payments[d.ref_id]}
        />
        {#if d.typical_payment != null}
          <button class="hint" title="The middle one of your last three full months" onclick={() => (payments[d.ref_id] = Number(d.typical_payment))}>
            usually {whole(Number(d.typical_payment))}
          </button>
        {/if}
      </td>
      <td class="num">
        {#if d.group === "cards"}
          <input
            type="number" min="0" step="10" aria-label="Monthly spending on {d.name}"
            class:changed={typed(spending)[d.ref_id] != null}
            placeholder={Number(d.monthly_charges).toFixed(2)}
            bind:value={spending[d.ref_id]}
          />
          {#if d.typical_charges != null}
            <button class="hint" title="The middle one of your last three full months" onclick={() => (spending[d.ref_id] = Number(d.typical_charges))}>
              usually {whole(Number(d.typical_charges))}
            </button>
          {/if}
        {/if}
      </td>
      <td class="when">
        {#if d.clear_on}{monthOf(d.clear_on)}{:else}<span class:bad={growing}>{whole(end)} {growing ? "and growing," : "left,"} {last}</span>{/if}
        {#if trying && d.clear_on !== d.plan_clear_on}
          <span class="sub">plan: {d.plan_clear_on ? monthOf(d.plan_clear_on) : `after ${last}`}</span>
        {/if}
      </td>
      <td class="num">{fmtMoney(d.interest)}</td>
    </tr>
  {/each}
{/snippet}

{#if error}<p class="error">{error}</p>{/if}

{#if data && !data.debts.length && !data.savings.length}
  <p class="panel">No cards, loans or savings to project yet.</p>
{:else if data}
  <section class="tiles">
    <div class="tile">
      <span class="label">Everything but the mortgage paid off</span>
      <span class="value">{clearAt >= 0 ? labels[clearAt] : `After ${last}`}</span>
      <span class="sub">
        {#if trying && clearAt !== planClearAt}plan: {planClearAt >= 0 ? labels[planClearAt] : `after ${last}`}
        {:else if clearAt < 0}{fmtMoney(owed.at(-1))} left by then
        {:else}from {fmtMoney(owed[0])} today{/if}
      </span>
    </div>
    <div class="tile">
      <span class="label">Going to debt each month</span>
      <span class="value">{fmtMoney(monthly)}</span>
      <span class="sub">{@render versus(monthly, planMonthly, "neither")}</span>
    </div>
    <div class="tile">
      <span class="label">Interest by {last}</span>
      <span class="value">{fmtMoney(data.interest)}</span>
      <span class="sub">{@render versus(Number(data.interest), Number(data.plan_interest), "less")}</span>
    </div>
    <div class="tile">
      <span class="label">Savings by {last}</span>
      <span class="value">{fmtMoney(saved.at(-1))}</span>
      <span class="sub">from {fmtMoney(saved[0])} today</span>
    </div>
  </section>

  {#if split}
    <section class="panel split">
      <div class="head">
        <h2>Where a month's money goes</h2>
        <span class="left" class:bad={split.left < 0}>
          {split.left < 0 ? `${whole(-split.left)} short` : `${whole(split.left)} left over`}
          {#if trying}<span class="sub">{@render versus(split.left, split.planLeft, "more")}</span>{/if}
        </span>
      </div>
      <div class="bar" aria-hidden="true">
        {#each split.parts as p}<span style:width="{share(p.value)}%" style:background={p.color}></span>{/each}
      </div>
      <ul>
        <li><span class="swatch none"></span>Income <strong>{whole(split.income)}</strong></li>
        {#each split.parts as p}
          <li><span class="swatch" style:background={p.color}></span>{p.name} <strong>{whole(p.value)}</strong></li>
        {/each}
      </ul>
      <p class="note">
        An average of the months ahead, from your detected paychecks. Everyday spending is what you usually spend
        straight from your bank accounts; what goes on a card counts through that card's payment.
      </p>
    </section>
  {/if}

  {#if data.missing.length || noRate.length || noPayment.length}
    <section class="panel gaps">
      <h2>Missing from this picture</h2>
      <ul>
        {#if data.missing.length}
          <li>
            No balance known, so not counted:
            {#each data.missing as m, i}{i ? ", " : " "}<strong>{m.name}</strong>{#if m.payment != null}&nbsp;({fmtMoney(m.payment)}){/if}{/each}.
            Add each one's balance and rate in the debt list under Bills &amp; debt.
          </li>
        {/if}
        {#if noRate.length}
          <li>No rate known, so shown with no interest: <strong>{noRate.map((d) => d.name).join(", ")}</strong>. Set it in the debt list under Bills &amp; debt.</li>
        {/if}
        {#if noPayment.length}
          <li>No payment known, so shown as never going down: <strong>{noPayment.map((d) => d.name).join(", ")}</strong>.</li>
        {/if}
      </ul>
    </section>
  {/if}

  <section class="panel">
    <div class="head">
      <div class="tabs" role="group" aria-label="What to chart">
        {#each VIEWS as [key, label]}
          <button class:active={view === key} aria-pressed={view === key} onclick={() => (view = key)}>{label}</button>
        {/each}
      </div>
      <div class="tabs" role="group" aria-label="How to chart it">
        <button class:active={!stacked} aria-pressed={!stacked} onclick={() => (stacked = false)}>Lines</button>
        <button class:active={stacked} aria-pressed={stacked} onclick={() => (stacked = true)}>Stacked</button>
      </div>
      <label>
        Look ahead
        <select bind:value={months}>
          <option value={12}>1 year</option>
          <option value={24}>2 years</option>
          <option value={36}>3 years</option>
          <option value={60}>5 years</option>
        </select>
      </label>
    </div>
    <div class="chart" bind:this={el} role="img" aria-label="Balances by month for each debt; the figures are in the tables below"></div>
  </section>

  <section class="panel">
    <div class="head">
      <h2>Try different numbers</h2>
      <div class="actions">
        {#if hasTypical}<button onclick={() => useTypical(cards)}>Use my usual months</button>{/if}
        <button onclick={reset} disabled={!trying}>Back to the plan</button>
      </div>
    </div>
    <p class="note">
      Changes here start next month and aren't saved. The plan counts only recurring bills as card spending, so put in
      what you really spend on a card to see where it's headed.
    </p>
    <div class="scroll">
      <table>
        <thead>
          <tr>
            <th>Debt</th>
            <th class="num">Rate</th>
            <th class="num">Owed now</th>
            <th class="num">Payment a month</th>
            <th class="num">Spending a month</th>
            <th>Paid off</th>
            <th class="num">Interest by {last}</th>
          </tr>
        </thead>
        <tbody>
          {#if cards.length}{@render rows("Cards", cards)}{/if}
          {#if loans.length}{@render rows("Loans", loans)}{/if}
        </tbody>
        <tfoot>
          <tr>
            <td>Total</td>
            <td></td>
            <td class="num">{fmtMoney(owed[0])}</td>
            <td class="num">{fmtMoney(monthly - amount(extra))}</td>
            <td class="num">{fmtMoney(cards.reduce((s, d) => s + charge(d), 0))}</td>
            <td>{clearAt >= 0 ? labels[clearAt] : `after ${last}`}</td>
            <td class="num">{fmtMoney(data.interest)}</td>
          </tr>
        </tfoot>
      </table>
    </div>
    <div class="more">
      <label>Send to the top debt now <input type="number" min="0" step="50" placeholder="0" bind:value={once} /></label>
      <label>Extra to it each month <input type="number" min="0" step="25" placeholder="0" bind:value={extra} /></label>
      <label class="check"><input type="checkbox" bind:checked={roll} /> When a debt is paid off, put its payment toward the next one</label>
    </div>
  </section>

  <details class="panel">
    <summary>Month-by-month figures</summary>
    <div class="scroll">
      <table>
        <thead>
          <tr>
            <th>Month end</th>
            {#each [...cards, ...loans] as d (d.ref_id)}<th class="num">{d.name}</th>{/each}
            <th class="num">Total owed</th>
            {#if trying}<th class="num">Current plan</th>{/if}
            {#each data.savings as s (s.ref_id)}<th class="num">{s.name}</th>{/each}
          </tr>
        </thead>
        <tbody>
          {#each labels as label, i}
            <tr>
              <td>{label}</td>
              {#each [...cards, ...loans] as d (d.ref_id)}<td class="num">{fmtMoney(d.balances[i])}</td>{/each}
              <td class="num strong">{fmtMoney(owed[i])}</td>
              {#if trying}<td class="num">{fmtMoney(planOwed[i])}</td>{/if}
              {#each data.savings as s (s.ref_id)}<td class="num">{fmtMoney(s.balances[i])}</td>{/each}
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  </details>
{/if}

<style>
  .panel {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 1rem;
    margin: 0 0 1rem;
    min-width: 0;
  }
  .tiles {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: 1rem;
    margin-bottom: 1rem;
  }
  .tile {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 0.9rem 1rem;
    display: flex;
    flex-direction: column;
    gap: 0.2rem;
    min-width: 0;
  }
  .label,
  .sub {
    color: var(--muted);
    font-size: 0.82rem;
  }
  .value {
    font-size: 1.5rem;
    font-weight: 700;
  }
  .bad {
    color: var(--danger);
  }
  .good {
    color: var(--accent);
  }
  .gaps {
    border-color: var(--warn);
    font-size: 0.9rem;
  }
  .gaps ul {
    margin: 0.5rem 0 0;
    padding-left: 1.1rem;
  }
  h2 {
    font-size: 1rem;
    margin: 0;
  }
  .head {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 0.6rem 1rem;
  }
  .tabs,
  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: 0.4rem;
  }
  .tabs button,
  .actions button {
    font-size: 0.85rem;
    padding: 0.3rem 0.7rem;
  }
  .tabs button.active {
    background: var(--accent-dim);
    border-color: var(--accent);
    color: var(--accent);
  }
  .split .left {
    font-size: 1.2rem;
    font-weight: 600;
  }
  .split .left .sub {
    margin-left: 0.5rem;
    font-weight: 400;
  }
  .split .bar {
    display: flex;
    gap: 2px;
    height: 14px;
    margin: 0.7rem 0;
    border-radius: 4px;
    overflow: hidden;
    background: var(--panel-2);
  }
  .split ul {
    display: flex;
    flex-wrap: wrap;
    gap: 0.4rem 1.4rem;
    margin: 0 0 0.6rem;
    padding: 0;
    list-style: none;
  }
  .swatch.none {
    display: none;
  }
  .chart {
    height: 380px;
    margin-top: 0.8rem;
  }
  .note {
    color: var(--muted);
    font-size: 0.82rem;
    margin: 0.5rem 0 0;
  }
  .more {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.7rem 1.4rem;
    margin-top: 0.9rem;
    font-size: 0.88rem;
  }
  .check {
    display: flex;
    align-items: center;
    gap: 0.4rem;
  }
  input[type="number"] {
    width: 6.5rem;
    text-align: right;
  }
  td input::placeholder {
    color: var(--text);
    opacity: 0.8;
  }
  input.changed {
    border-color: var(--accent);
    color: var(--accent);
  }
  button:disabled {
    opacity: 0.45;
    cursor: default;
  }
  button.hint {
    display: block;
    margin: 0.15rem 0 0 auto;
    padding: 0;
    background: none;
    border: none;
    color: var(--accent);
    font-size: 0.75rem;
    text-decoration: underline dotted;
  }
  summary {
    cursor: pointer;
  }
  .scroll {
    overflow-x: auto;
    margin-top: 0.8rem;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.87rem;
  }
  th,
  td {
    padding: 0.4rem 0.6rem;
    border-bottom: 1px solid var(--panel-2);
    text-align: left;
    white-space: nowrap;
  }
  th {
    color: var(--muted);
    max-width: 11rem;
    white-space: normal;
    vertical-align: bottom;
  }
  tr.group th {
    color: var(--text);
    padding-top: 0.8rem;
  }
  tfoot td {
    font-weight: 600;
    border-bottom: none;
  }
  td .sub {
    display: block;
    font-size: 0.75rem;
  }
  .swatch {
    display: inline-block;
    width: 0.7rem;
    height: 0.7rem;
    border-radius: 3px;
    margin-right: 0.5rem;
  }
  .num {
    text-align: right;
    font-variant-numeric: tabular-nums;
  }
  .strong {
    font-weight: 600;
  }
  .error {
    color: var(--danger);
  }
</style>
