<script>
  // The categories to pick from, for inside a <select>. Values are the item
  // names, which are unique; with `whole`, a group itself can be picked too,
  // as "group:Food".
  let { groups = [], whole = false } = $props();
</script>

{#each groups as g (g.group)}
  {#if whole || g.items.length}
    <optgroup label={g.group}>
      {#if whole}<option value={`group:${g.group}`}>All {g.group}</option>{/if}
      {#each g.items as c (c.label)}<option value={c.label}>{c.label}</option>{/each}
    </optgroup>
  {/if}
{/each}
