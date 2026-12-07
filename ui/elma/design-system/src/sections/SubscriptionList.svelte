<script lang="ts">
  import Button from '../components/Button.svelte';
  import EmptyState from '../components/EmptyState.svelte';
  import Notice from '../patterns/Notice.svelte';
  import PageHeader from '../patterns/PageHeader.svelte';
  import SubscriptionCard from './SubscriptionCard.svelte';
  import { subscriptionKey, subscriptionProviderOrder, subscriptionProviderSlots, subscriptionVendor,
    type OpenSubscriptionUsage, type RenameSubscription, type SubscriptionAvailability, type SubscriptionRecord, type SubscriptionView,
  } from './seqoya-subscriptions';

  let {
    view = { connected: false }, embedded = false,
    onRefresh, onOpenUsage, onRenameSubscription,
  }: {
    view?: SubscriptionView;
    embedded?: boolean;
    onRefresh?: () => void;
    onOpenUsage?: OpenSubscriptionUsage;
    onRenameSubscription?: RenameSubscription;
  } = $props();
  const failures = $derived(view.listing?.drivers.filter(entry => entry.error) ?? []);
  const rows = $derived(view.orderedCards?.map(({ driver, subscription, availability, displayName, unavailableMessage }) =>
    row(driver, subscription, availability ?? (!view.connected ? 'stale' : undefined), displayName, unavailableMessage))
    ?? (view.listing?.drivers ?? []).flatMap(({ driver, subscriptions, error }) => {
    const stale = !view.connected || !!view.error || !!error;
    const accounts = (subscriptions ?? []).map(subscription =>
      row(driver, subscription, stale ? 'stale' : undefined));
    if (error && subscriptions === undefined) {
      for (const [slotDriver, family] of subscriptionProviderSlots) {
        if (slotDriver === driver) {
          accounts.push(row(driver, { id: family, family, label: '', auth: 'unknown', state: 'unknown' }, 'unverified'));
        }
      }
    }
    return accounts;
  }).sort((a, b) => a.rank - b.rank || a.vendor.localeCompare(b.vendor) || a.subscription.label.localeCompare(b.subscription.label)
    || a.driver.localeCompare(b.driver) || a.subscription.id.localeCompare(b.subscription.id)));
  const unavailable = $derived(rows.filter(row => row.availability !== undefined).length);
  const count = $derived(view.orderedCards?.length ?? (view.listing && (!failures.length || rows.length) ? rows.length - unavailable : undefined));

  function row(driver: string, subscription: SubscriptionRecord, availability?: SubscriptionAvailability,
    displayName?: string, unavailableMessage?: string) {
    return {
      driver, subscription, availability, displayName, unavailableMessage, vendor: subscriptionVendor(driver, subscription.family),
      rank: subscriptionProviderOrder.get(subscriptionKey(driver, subscription.family)) ?? subscriptionProviderOrder.size,
    };
  }
</script>

<section class="stack" aria-label="Subscriptions">
  <div class="row spread">
    {#if !embedded}
      <PageHeader title="Subscriptions" description="Driver accounts and CLI Proxy allowances." {count} />
    {:else if count !== undefined}
      <p class="small muted">{count} {count === 1 ? 'subscription' : 'subscriptions'}{unavailable ? ` · ${unavailable} unavailable` : ''}</p>
    {/if}
    <div class="subscription-actions">
      <Button label="Refresh" onclick={onRefresh} busy={view.loading} disabled={!view.connected || !onRefresh}
        title="Reread stored accounts and usage" />
    </div>
  </div>
  {#if !view.connected}
    <Notice message={view.listing ? 'Showing the last account list while disconnected.' : 'Waiting for the installation connection…'} tone={view.listing ? 'warning' : 'info'} />
  {:else if view.loading}
    <Notice message={view.listing ? 'Refreshing subscriptions…' : 'Loading subscriptions…'} />
  {:else if view.error}
    <Notice role="alert" tone="warning" message={(view.listing ? 'Refresh failed. Showing the last account list. ' : 'Could not load subscriptions. ') + view.error} />
  {/if}
  {#if view.evidenceError}<Notice tone="warning" message={view.evidenceError} />{/if}
  {#each failures as failure (failure.driver)}
    <Notice tone="warning" message={`Could not read the ${failure.driver} driver. ${failure.error?.message ?? ''}`} />
  {/each}
  {#if rows.length}
    <ul class="accounts" aria-label="Subscription accounts">
      {#each rows as { driver, subscription, availability, displayName, unavailableMessage } (subscriptionKey(driver, subscription.id))}
        <SubscriptionCard {driver} {subscription} {view} {availability} {displayName} {unavailableMessage} {onOpenUsage} onRename={onRenameSubscription} />
      {/each}
    </ul>
  {:else if view.listing && !failures.length}
    <div class="panel">
      <EmptyState title="No subscriptions found" action="" description={view.listing.drivers.length ? 'No Driver accounts or CLI Proxy allowances were found.' : 'The installation’s backend found no installed drivers.'} />
    </div>
  {/if}
</section>

<style>
  .subscription-actions { margin-inline-start: auto; }
  .accounts { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 24rem), 1fr)); gap: 12px; list-style: none; margin: 0; padding: 0; }
</style>
