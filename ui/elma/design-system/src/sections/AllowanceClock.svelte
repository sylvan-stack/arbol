<script lang="ts">
  import { allowanceLengthLabel, allowanceTimeLeftShare, type SubscriptionWindow } from './seqoya-subscriptions';

  let { window, label }: { window: SubscriptionWindow; label: string } = $props();
  const length = $derived(allowanceLengthLabel(window));
  const share = $derived(allowanceTimeLeftShare(window));
  const waiting = $derived(window.next === 'awaitingRenewal');
  const ticks = Array.from({ length: 12 }, (_, hour) => {
    const angle = hour / 12 * 2 * Math.PI;
    const [outer, inner] = [19.5, hour % 3 ? 17.5 : 16.5];
    return { x1: 22 + inner * Math.sin(angle), y1: 22 - inner * Math.cos(angle),
      x2: 22 + outer * Math.sin(angle), y2: 22 - outer * Math.cos(angle), major: hour % 3 === 0 };
  });
  // The wedge runs clockwise from twelve to the hand, so it shrinks as the window runs out.
  const hand = $derived(share === undefined ? undefined : {
    x: 22 + 16 * Math.sin(share * 2 * Math.PI), y: 22 - 16 * Math.cos(share * 2 * Math.PI),
  });
  const wedge = $derived(share === undefined || share <= 0 || share >= .999 || !hand ? undefined
    : `M22,22 L22,6 A16,16 0 ${share > .5 ? 1 : 0} 1 ${hand.x},${hand.y} Z`);
</script>

<svg class="allowance-clock" class:waiting width="44" height="44" viewBox="0 0 44 44" role="img" aria-label={label}>
  <circle class="face" cx="22" cy="22" r="20.5" />
  {#if share !== undefined && share >= .999}
    <circle class="time-left" cx="22" cy="22" r="16" />
  {:else if wedge}
    <path class="time-left" d={wedge} />
  {/if}
  {#each ticks as tick}
    <line class:major={tick.major} class="tick" x1={tick.x1} y1={tick.y1} x2={tick.x2} y2={tick.y2} />
  {/each}
  {#if hand && share !== undefined && share < .999}
    <line class="hand" x1="22" y1="22" x2={hand.x} y2={hand.y} />
  {/if}
  <circle class="hub" cx="22" cy="22" r="9" />
  <text x="22" y="22" dominant-baseline="central" text-anchor="middle">{length}</text>
</svg>

<style>
  .allowance-clock { display: block; flex: none; }
  .face { fill: var(--inset); stroke: var(--border); }
  .time-left { fill: color-mix(in srgb, var(--success) 55%, transparent); }
  .tick { stroke: var(--muted); stroke-width: .8; }
  .tick.major { stroke-width: 1.4; }
  .hand { stroke: var(--text); stroke-width: 1.6; stroke-linecap: round; }
  .hub { fill: var(--inset); }
  text { fill: var(--text); font: 600 10.5px var(--font-ui); font-variant-numeric: tabular-nums; }
  .waiting { opacity: .5; }
</style>
