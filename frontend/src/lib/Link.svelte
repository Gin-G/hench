<script>
  import { onMount } from "svelte";
  import { api } from "./api.js";

  // itemId set => Link "update mode" (re-auth an existing Item).
  // returned => the address a bank's own login page sent the browser back to;
  // Plaid finishes the connection from it.
  let { itemId = null, label = "Connect a bank", danger = false, returned = null, onDone = () => {} } = $props();

  let busy = $state(false);
  let error = $state(null);

  // What was being connected, kept while the bank's login replaces this page.
  // In localStorage because a bank's app can come back in a new tab.
  const KEPT = "hench:plaid-link";
  const forget = () => localStorage.removeItem(KEPT);

  onMount(() => {
    if (!returned) return;
    let kept = null;
    try { kept = JSON.parse(localStorage.getItem(KEPT)); } catch {}
    if (kept?.token) open(kept);
    else error = "Your bank sent you back, but the connection wasn't started in this browser. Please connect it again.";
  });

  // Plaid's script comes from their server when the page opens. If that
  // failed (offline, a content blocker), try once more now.
  function plaid() {
    if (window.Plaid) return Promise.resolve(window.Plaid);
    return new Promise((resolve, reject) => {
      const failed = () =>
        reject("Couldn't load Plaid, which connects your bank. Check your connection, or allow cdn.plaid.com in your ad blocker.");
      const script = document.createElement("script");
      script.src = "https://cdn.plaid.com/link/v2/stable/link-initialize.js";
      script.onload = () => (window.Plaid ? resolve(window.Plaid) : failed());
      script.onerror = failed;
      document.head.append(script);
    });
  }

  // kept: carry on a connection that left for the bank's login page.
  async function open(kept = null) {
    const target = kept ? kept.itemId : itemId;
    busy = true;
    error = null;
    try {
      const Plaid = await plaid();
      const token = kept?.token ?? (await api.createLinkToken(itemId)).link_token;
      if (!kept) localStorage.setItem(KEPT, JSON.stringify({ token, itemId }));
      const handler = Plaid.create({
        token,
        ...(kept ? { receivedRedirectUri: returned } : {}),
        onSuccess: async (public_token) => {
          forget();
          try {
            if (target) {
              // Update mode: token unchanged, just resync. Done either way,
              // so the header shows whether the connection came back.
              try {
                await api.syncNow(target);
              } finally {
                onDone();
              }
              return;
            } else {
              await api.exchangePublicToken(public_token);
            }
            onDone();
          } catch (e) {
            error = String(e);
          } finally {
            busy = false;
          }
        },
        onExit: (err) => {
          forget();
          busy = false;
          if (err) error = err.error_message || err.display_message || "Link exited";
        },
      });
      handler.open();
    } catch (e) {
      error = String(e);
      busy = false;
    }
  }
</script>

<button class:primary={!itemId && !danger} class:danger onclick={() => open()} disabled={busy}>
  {busy ? "Opening…" : label}
</button>
{#if error}
  <span style="color: var(--danger); margin-left: 0.5rem;">{error}</span>
{/if}
