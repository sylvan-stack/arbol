<script lang="ts">
  import type { Snippet } from 'svelte';
  import WorkspaceShell from '../patterns/WorkspaceShell.svelte';
  import type { SubscriptionView, OpenSubscriptionUsage, RenameSubscription } from '../sections/seqoya-subscriptions';
  import type { VigorView } from '../sections/seqoya-vigor';
  import type { WorkspaceTrunkSelector } from '../types';
  import IntelligenceProviders, { providerTabInsignia } from './IntelligenceProviders.svelte';

  let {
    trunk, trunkSelector, headerWindowControls, connectionStatus = '', fitted = false,
    theme = $bindable(''), uiScale = $bindable(0), appearanceReady = true, onAppearanceChange,
    routingEnabled = false, subscriptions, vigor, onRefreshSubscriptions, onRefreshVigor, onTabChange,
    onOpenUsage, onRenameSubscription,
  }: {
    trunk?: string;
    trunkSelector?: WorkspaceTrunkSelector;
    headerWindowControls?: Snippet;
    connectionStatus?: string;
    fitted?: boolean;
    theme?: string;
    uiScale?: number;
    appearanceReady?: boolean;
    onAppearanceChange?: () => void;
    routingEnabled?: boolean;
    subscriptions?: SubscriptionView;
    vigor?: VigorView;
    onRefreshSubscriptions?: () => void;
    onRefreshVigor?: () => void;
    onTabChange?: (tab: string) => void;
    onOpenUsage?: OpenSubscriptionUsage;
    onRenameSubscription?: RenameSubscription;
  } = $props();

  let tab = $state('Subscriptions');
</script>

{#snippet connection()}<span role="status">{connectionStatus}</span>{/snippet}

<WorkspaceShell workspace="Seqoya" headerTitle="Seqoya Lab" current="Intelligence Providers"
  destinations={['Intelligence Providers']} {trunk} {trunkSelector} {headerWindowControls}
  insignia={{ label: providerTabInsignia[tab], compact: true }}
  headerAppearance={appearanceReady ? 'enabled' : 'disabled'} bind:theme bind:uiScale {onAppearanceChange}
  status={connectionStatus ? connection : null} navigationFooter={false} {fitted}>
  <div class="page-content seqoya-page">
    <IntelligenceProviders bind:tab {routingEnabled} {subscriptions} {vigor} {onRefreshSubscriptions} {onRefreshVigor}
      {onTabChange} {onOpenUsage} {onRenameSubscription} />
  </div>
</WorkspaceShell>

<style>
  .seqoya-page { min-height: 0; overflow: auto; }
</style>
