<script>
  import { api } from "./api.js";

  // itemId set => Link "update mode" (re-auth an existing Item).
  let { itemId = null, label = "Connect a bank", danger = false, onDone = () => {} } = $props();

  let busy = $state(false);
  let error = $state(null);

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

  async function open() {
    busy = true;
    error = null;
    try {
      const Plaid = await plaid();
      const { link_token } = await api.createLinkToken(itemId);
      const handler = Plaid.create({
        token: link_token,
        onSuccess: async (public_token) => {
          try {
            if (itemId) {
              // Update mode: token unchanged, just resync. Done either way,
              // so the header shows whether the connection came back.
              try {
                await api.syncNow(itemId);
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

<button class:primary={!itemId && !danger} class:danger onclick={open} disabled={busy}>
  {busy ? "Opening…" : label}
</button>
{#if error}
  <span style="color: var(--danger); margin-left: 0.5rem;">{error}</span>
{/if}
