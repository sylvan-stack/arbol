<script lang="ts">
  import Tooltip from '../components/Tooltip.svelte';
  import AllowanceClock from './AllowanceClock.svelte';
  import {
    allowanceWindowLabel, allowanceWindowType, formatSubscriptionCardTime,
    type SubscriptionBalance, type SubscriptionWindow,
  } from './seqoya-subscriptions';

  let { window, balance }: { window: SubscriptionWindow; balance?: never } | {
    window?: never; balance: SubscriptionBalance;
  } = $props();
  const percent = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
  const date = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
  const quotaRemaining = $derived(window?.next === 'awaitingRenewal' ? undefined : share(window?.remainingPercent));
  const balanceUsed = $derived(share(balance?.usedPercent));
  const remaining = $derived(balanceUsed === undefined ? quotaRemaining : 100 - balanceUsed);
  const used = $derived(remaining === undefined ? undefined : 100 - remaining);
  const timeLeft = $derived(!window ? '' : window.next === 'awaitingRenewal' ? 'Awaiting next allowance'
    : window.pendingStart ? 'Starts with next use' : window.resetsAt === null ? 'No scheduled end'
    : [(window.next === 'projected' ? 'Next · ' : '') + (window.approximateReset ? '≈ ' : '') + duration(window.remainingMinutes),
      window.resetsAt ? 'resets ' + formatSubscriptionCardTime(window.resetsAt) : ''].filter(Boolean).join(' · '));
  const resetTip = $derived(window ? [
    window.resetsAt ? (window.approximateReset ? 'Resets around ' : 'Resets at ') + formatSubscriptionCardTime(window.resetsAt)
      : window.pendingStart ? 'Starts with the next use and resets after ' + allowanceWindowLabel(window) + '.'
      : window.resetsAt === null ? 'No scheduled reset' : 'Reset time awaits a provider reading.',
    window.next === 'projected' ? 'Estimated next allowance.' : '',
    window.expiresAt === 0 ? 'Never expires.'
      : window.expiresAt ? 'Allowance expires ' + formatSubscriptionCardTime(window.expiresAt) + '.' : '',
    window.source && window.observedAt
      ? window.source + ' · Read ' + formatSubscriptionCardTime(window.observedAt) : '',
  ].filter(Boolean).join('\n') : '');

  function share(value?: number): number | undefined {
    return value !== undefined && Number.isFinite(value) ? Math.min(100, Math.max(0, value)) : undefined;
  }
  function duration(value?: number) {
    if (value === undefined) return 'Awaiting reading';
    if (value < 1) return 'Under 1 min left';
    const minutes = Math.floor(value);
    const days = Math.floor(minutes / 1440);
    const hours = Math.floor(minutes / 60) % 24;
    return [days ? days + ' d' : '', hours ? hours + ' h' : '',
      minutes % 60 ? minutes % 60 + ' min' : ''].filter(Boolean).join(' ') + ' left';
  }
</script>

{#snippet bar(label: string, availableLabel: string)}
  <div class="bar" role="progressbar" aria-label={label}
    aria-valuemin="0" aria-valuemax="100" aria-valuenow={remaining}
    aria-valuetext={remaining === undefined ? 'Unavailable' : percent.format(remaining) + '% ' + availableLabel.toLowerCase()}>
    {#if remaining !== undefined}
      <span class="remaining" style:width={remaining + '%'}></span>
    {/if}
  </div>
{/snippet}

{#if balance}
  <section class="allowance balance" aria-label="API token balance">
    {@render bar('Available API balance since top-up', 'Available')}
    <div class="bar-labels">
      <span>Available <strong>{remaining === undefined ? '—' : percent.format(remaining) + '%'}</strong></span>
      {#if balance.paymentDate}
        <span>Used <strong>{used === undefined ? '—' : percent.format(used) + '%'}</strong> since top-up on
          <time datetime={balance.paymentDate}>{date.format(new Date(`${balance.paymentDate}T00:00:00Z`))}</time></span>
      {:else}
        <span>Top-up history unavailable</span>
      {/if}
    </div>
  </section>
{:else if window}
  <section class="allowance window-row" class:waiting={window.next === 'awaitingRenewal'}
    aria-label={window.label} data-window-type={allowanceWindowType(window)}>
    <AllowanceClock {window} label={allowanceWindowLabel(window) + ' window · ' + timeLeft} />
    <div class="usage">
      {@render bar(window.label + ' remaining allowance', 'Remaining')}
      <div class="bar-labels">
        <span>Remaining <strong>{remaining === undefined ? '—' : percent.format(remaining) + '%'}</strong></span>
        <Tooltip text={resetTip}>
          <button class="time-remaining" aria-label={'Time remaining: ' + timeLeft + '. ' + resetTip}>{timeLeft}</button>
        </Tooltip>
      </div>
    </div>
  </section>
{/if}

<style>
  .window-row { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 12px; align-items: center; }
  .window-row.waiting .usage { opacity: .6; }
  .bar { height: 10px; border-radius: 999px; background: var(--border); display: flex; justify-content: flex-start; overflow: hidden; }
  .remaining { display: block; height: 100%; background: var(--accent); border-radius: 999px 0 0 999px; }
  .bar-labels { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 4px 12px; margin-top: 5px; font-size: .85em; color: var(--muted); }
  .bar-labels strong { margin-left: 4px; font-weight: 500; color: var(--text); font-variant-numeric: tabular-nums; }
  .bar-labels :global(.tooltip-wrap) { min-width: 0; margin-inline-start: auto; text-align: end; }
  .time-remaining { padding: 0; border: 0; background: transparent; color: var(--muted); font: inherit; text-align: end; font-variant-numeric: tabular-nums; text-decoration: underline dotted var(--muted); text-underline-offset: 4px; cursor: help; }
</style>
