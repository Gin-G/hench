// All calls go through /api; Traefik (prod) / Vite proxy (dev) strip the
// prefix so the FastAPI backend serves these routes at root.
const BASE = "/api";

async function req(path, opts = {}) {
  const res = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    let detail;
    try { detail = JSON.parse(text).detail; } catch {}
    throw new Error(typeof detail === "string" ? detail : `${res.status} ${res.statusText}: ${text}`);
  }
  if (res.status === 204) return null;
  return res.json();
}

export const api = {
  // Link
  createLinkToken: (itemId = null) =>
    req("/link/create_link_token", {
      method: "POST",
      body: JSON.stringify({ item_id: itemId }),
    }),
  exchangePublicToken: (publicToken) =>
    req("/link/exchange", {
      method: "POST",
      body: JSON.stringify({ public_token: publicToken }),
    }),
  // What removing a bank would delete, and removing it.
  bankContents: (itemId) => req(`/link/${encodeURIComponent(itemId)}`),
  removeBank: (itemId) => req(`/link/${encodeURIComponent(itemId)}`, { method: "DELETE" }),
  // Who is signed in; everything else returned is theirs alone.
  me: () => req("/me"),
  items: () => req("/items"),
  syncNow: (itemId = null) =>
    req(`/sync${itemId ? `?item_id=${encodeURIComponent(itemId)}` : ""}`, {
      method: "POST",
    }),

  // Sankey
  sankey: (month) => req(`/sankey${month ? `?month=${month}` : ""}`),
  months: () => req("/sankey/months"),
  categories: () => req("/categories"),

  // Transactions
  transactions: (params = {}) => {
    const q = new URLSearchParams(
      Object.entries(params).filter(([, v]) => v !== null && v !== "" && v !== undefined)
    );
    return req(`/transactions${q.toString() ? `?${q}` : ""}`);
  },
  setCategory: (txnId, categoryPrimary, categoryDetailed = null) =>
    req(`/transactions/${encodeURIComponent(txnId)}/category`, {
      method: "PUT",
      body: JSON.stringify({
        category_primary: categoryPrimary,
        category_detailed: categoryDetailed,
      }),
    }),
  clearCategory: (txnId) =>
    req(`/transactions/${encodeURIComponent(txnId)}/category`, {
      method: "DELETE",
    }),

  // Category rules. Changing one refiles past transactions too.
  rules: () => req("/rules"),
  ruleMatches: (rule) => req("/rules/matches", { method: "POST", body: JSON.stringify(rule) }),
  createRule: (rule) => req("/rules", { method: "POST", body: JSON.stringify(rule) }),
  deleteRule: (id) => req(`/rules/${id}`, { method: "DELETE" }),

  // Bills and debt
  bills: () => req("/bills"),
  createBill: (bill) => req("/bills", { method: "POST", body: JSON.stringify(bill) }),
  updateBill: (id, changes) =>
    req(`/bills/${id}`, { method: "PATCH", body: JSON.stringify(changes) }),
  deleteBill: (id) => req(`/bills/${id}`, { method: "DELETE" }),
  markBillPaid: (id) => req(`/bills/${id}/paid`, { method: "POST" }),
  upcoming: (days = 30) => req(`/upcoming?days=${days}`),
  ledger: (days = 30) => req(`/ledger?days=${days}`),
  debts: () => req("/debts"),
  plan: () => req("/plan"),
  roadmap: (body) => req("/roadmap", { method: "POST", body: JSON.stringify(body) }),
  googleStatus: () => req("/oauth/google/status"),
  disconnectGoogle: () => req("/oauth/google", { method: "DELETE" }),
  // A full-page navigation, not a fetch: it redirects out to Google.
  googleConnectUrl: `${BASE}/oauth/google/start`,
  accounts: () => req("/accounts"),
  renameAccount: (accountId, nickname) =>
    req(`/accounts/${encodeURIComponent(accountId)}`, {
      method: "PATCH",
      body: JSON.stringify({ nickname }),
    }),
  // Which bank account a card or loan is paid from; null for checking.
  setAccountPayFrom: (accountId, payFromAccountId) =>
    req(`/accounts/${encodeURIComponent(accountId)}`, {
      method: "PATCH",
      body: JSON.stringify({ pay_from_account_id: payFromAccountId }),
    }),
  // APR override and promo fields on a card or loan; null clears each.
  updateAccount: (accountId, changes) =>
    req(`/accounts/${encodeURIComponent(accountId)}`, {
      method: "PATCH",
      body: JSON.stringify(changes),
    }),
  hiddenStreams: () =>
    req("/recurring?include_hidden=true").then((streams) =>
      streams.filter((s) => s.hidden)
    ),
  // The amount chosen for one card or loan payment, by its due date; null
  // goes back to the usual amount. Other months are left alone.
  setPaymentPlan: (source, refId, dueDate, amount) =>
    req("/payment-plans", {
      method: "PUT",
      body: JSON.stringify({ source, ref_id: refId, due_date: dueDate, amount }),
    }),
  // Hide a detected stream, or mark it debt, essential or optional.
  updateStream: (streamId, changes) =>
    req(`/recurring/${encodeURIComponent(streamId)}`, {
      method: "PATCH",
      body: JSON.stringify(changes),
    }),
  // Net worth, and what's owned and owed outside Plaid.
  networth: () => req("/networth"),

  // Budgets
  budgets: () => req("/budgets"),
  createBudget: (budget) => req("/budgets", { method: "POST", body: JSON.stringify(budget) }),
  updateBudget: (id, changes) =>
    req(`/budgets/${id}`, { method: "PATCH", body: JSON.stringify(changes) }),
  deleteBudget: (id) => req(`/budgets/${id}`, { method: "DELETE" }),
  setBudgetAlerts: (enabled) =>
    req("/budgets/alerts", { method: "PUT", body: JSON.stringify({ enabled }) }),
  testBudgetAlert: () => req("/budgets/alerts/test", { method: "POST" }),
  createHolding: (holding) =>
    req("/holdings", { method: "POST", body: JSON.stringify(holding) }),
  updateHolding: (id, changes) =>
    req(`/holdings/${id}`, { method: "PATCH", body: JSON.stringify(changes) }),
  deleteHolding: (id) => req(`/holdings/${id}`, { method: "DELETE" }),
  setStreamHidden: (streamId, hidden) =>
    req(`/recurring/${encodeURIComponent(streamId)}`, {
      method: "PATCH",
      body: JSON.stringify({ hidden }),
    }),
};

// Human-friendly label for Plaid's SCREAMING_SNAKE_CASE categories.
export function prettyCategory(c) {
  if (!c) return "Uncategorized";
  // Already a display name (the cash-flow groups and items), not a Plaid code.
  if (/[a-z]/.test(c)) return c;
  return c
    .toLowerCase()
    .split("_")
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
    .join(" ");
}

// Accepts numbers or the decimal strings the bills/debt endpoints return.
export function fmtMoney(n) {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
  }).format(Number(n ?? 0));
}

// "YYYY-MM-DD" parsed as a local date; new Date(str) would read it as UTC
// midnight and show the previous day west of Greenwich.
export function parseDate(s) {
  const [y, m, d] = s.split("-").map(Number);
  return new Date(y, m - 1, d);
}

export function fmtDate(s, opts = { weekday: "short", month: "short", day: "numeric" }) {
  return parseDate(s).toLocaleDateString("en-US", opts);
}

export function relative(s) {
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const diff = Math.round((parseDate(s) - today) / 86400000);
  if (diff === 0) return "today";
  if (diff === 1) return "tomorrow";
  if (diff < 0) return `${-diff}d late`;
  return `in ${diff}d`;
}
