interface ModelLabel {
  model?: string;
  performance: 'Top' | 'High' | 'Medium' | 'Low';
  cost?: 'Expensive' | 'Moderate' | 'Cheap';
}

export type SubscriptionModelLabels = readonly [
  defaultModel: ModelLabel,
  ...additionalModels: (ModelLabel & { model: string })[],
];

/** Account data displayed by Seqoya Lab, including optional renderer annotations. */
export interface SubscriptionRecord {
  id: string;
  label: string;
  family: string;
  auth: string;
  state: string;
  createdAt?: string;
  checkedAt?: string;
  updatedAt?: string;
  allowance?: AllowanceView;
  metrics?: SubscriptionMetrics;
  modelLabels?: SubscriptionModelLabels;
  userScore?: number;
  problem?: { message: string };
  activity?: SubscriptionActivity;
  activityError?: string;
  lastUsage?: {
    fetchedAt: string;
    plan?: string;
    windows: {
      label: string;
      kind?: 'session' | 'weekly' | 'other';
      windowMinutes?: number;
      resource?: 'tokens' | 'credits' | 'calls';
      usedPercent?: number;
      resetsAt?: string;
      limitReached?: boolean;
    }[];
    extra?: {
      balances?: { currency: 'USD' | 'CNY'; amount: string }[];
      apiAvailable?: boolean;
      planCredits?: { total: string; remaining: string };
      rateLimitResetCredits?: unknown;
    };
  };
}

export interface SubscriptionWindow {
  label: string;
  windowMinutes?: number;
  resetsAt?: string | null;
  approximateReset?: boolean;
  expiresAt?: string | 0;
  remainingMinutes?: number;
  usedPercent?: number;
  remainingPercent?: number;
  outputTokensTotal?: number;
  outputTokensUsed?: number;
  outputTokensRemaining?: number;
  outputTokensPerHour?: number;
  calibrationDetail?: string;
  savedEstimateAt?: string;
  model?: string;
  estimateBasis?: string;
  source?: string;
  observedAt?: string;
  terminal?: boolean;
  pendingStart?: boolean;
  next?: 'projected' | 'awaitingRenewal';
}

export interface SubscriptionMetrics {
  issues?: string[];
  price?: SubscriptionPrice;
  estimatedTokenCost?: EstimatedTokenCost;
  tokenCostUnavailableReason?: string;
  windows: SubscriptionWindow[];
  balance?: SubscriptionBalance;
  passedBoundaries?: number[];
  limitResets?: {
    count?: number;
    observedAt?: string;
    entries: { label: string; expiresAt?: string | 0; expired?: boolean }[];
  };
}

export interface EstimatedTokenCost {
  perMillion: number;
  currency: 'USD' | 'CNY' | 'EUR';
  basis: string;
  window?: string;
  windowsPerMonth?: number;
}

export interface SubscriptionPrice {
  label: string;
  amount: number;
  currency: EstimatedTokenCost['currency'];
  months: number;
  source: 'payment' | 'list';
}

export interface SubscriptionBalance {
  availableTokens: number;
  usedTokens?: number;
  usedPercent?: number;
  paymentDate?: string;
  estimateBasis: string;
}

export type RenameSubscription = (
  driver: string, account: SubscriptionRecord, name: string,
) => Promise<void>;

export const defaultSubscriptionUserScore = 0.5;

export function isSubscriptionUserScore(value: unknown): value is number {
  return typeof value === 'number' && value >= 0 && value <= 1;
}

export type AllowanceWindowType = '5h' | 'week' | 'month' | 'other';

const tokenMillions = new Intl.NumberFormat(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export function allowanceTokenTotal(window: SubscriptionWindow): number | undefined {
  if (window.next === 'awaitingRenewal') return undefined;
  const { outputTokensTotal, outputTokensUsed, outputTokensRemaining } = window;
  if (validTokenCount(outputTokensTotal)) return outputTokensTotal;
  if (!validTokenCount(outputTokensUsed) || !validTokenCount(outputTokensRemaining)) return undefined;
  const total = outputTokensUsed + outputTokensRemaining;
  return validTokenCount(total) ? total : undefined;
}

function validTokenCount(value: number | undefined): value is number {
  return value !== undefined && Number.isFinite(value) && value >= 0;
}

export function formatAllowanceTokenTotal(tokens: number | undefined): string {
  if (tokens === undefined) return 'Unavailable';
  const millions = tokens / 1_000_000;
  if (millions > 0 && millions < 0.01) return '< ' + tokenMillions.format(0.01) + 'M';
  return '≈ ' + tokenMillions.format(millions) + 'M';
}

export function allowanceWindowType(window: SubscriptionWindow): AllowanceWindowType {
  if (window.windowMinutes === 300) return '5h';
  if (window.windowMinutes === 10_080) return 'week';
  if (window.windowMinutes !== undefined && window.windowMinutes >= 28 * 1440 && window.windowMinutes <= 32 * 1440
    || window.label.startsWith('Monthly,')) return 'month';
  return 'other';
}

export function allowanceWindowLabel(window: SubscriptionWindow): string {
  return { '5h': '5 hours', week: '7 days', month: 'a month', other: 'other' }[allowanceWindowType(window)];
}

/** Compact window length for the allowance clock: 5h, 7d or 1mo. */
export function allowanceLengthLabel(window: SubscriptionWindow): string {
  const minutes = window.windowMinutes;
  if (allowanceWindowType(window) === 'month') return '1mo';
  if (minutes === undefined || !Number.isFinite(minutes) || minutes <= 0) return '—';
  if (minutes % 1440 === 0) return minutes / 1440 + 'd';
  if (minutes < 60) return Math.round(minutes) + 'm';
  return Math.round(minutes / 60) + 'h';
}

/** Share of the window's time still ahead, from 0 to 1; unknown before a reading or while a window waits. */
export function allowanceTimeLeftShare(window: SubscriptionWindow): number | undefined {
  if (window.next === 'awaitingRenewal' || window.pendingStart) return undefined;
  const total = window.windowMinutes;
  const left = window.remainingMinutes;
  if (total === undefined || !(total > 0) || left === undefined || !Number.isFinite(left)) return undefined;
  return Math.min(1, Math.max(0, left / total));
}

export function sortAllowanceWindows(windows: readonly SubscriptionWindow[]): SubscriptionWindow[] {
  const rank = { '5h': 0, week: 1, month: 2, other: 3 };
  return [...windows].sort((a, b) => rank[allowanceWindowType(a)] - rank[allowanceWindowType(b)]
    || (a.windowMinutes ?? Infinity) - (b.windowMinutes ?? Infinity) || a.label.localeCompare(b.label));
}

/** Preserve familiar headings for Driver defaults, and show edited account names. */
export function subscriptionName(driver: string, account: SubscriptionRecord): string {
  const defaults: Record<string, string> = {
    anthropic: 'Anthropic', chatgpt: 'ChatGPT',
    zai: 'z.ai Coding Plan', 'kimi-coding': 'Kimi Code', deepseek: 'DeepSeek',
  };
  return account.label === defaults[account.family] || !account.label.trim()
    ? subscriptionVendor(driver, account.family) : account.label;
}

export type OpenSubscriptionUsage = (driver: string, subscription: string) => void;

export function canRefreshSubscriptionUsage(driver: string, account: SubscriptionRecord): boolean {
  return account.state === 'signed_in' && (
    (driver === 'codex' && account.family === 'chatgpt')
    || (driver === 'pi' && ['kimi-coding', 'zai', 'deepseek'].includes(account.family))
  );
}

export interface AllowanceView {
  quota?: {
    source: string;
    plan?: string;
    observedAt?: string;
    note?: string;
    credits?: { total: string; remaining: string };
    windows: { label: string; remainingPercent?: number; resetsAt?: string; approximateReset?: boolean; windowMinutes?: number; elapsed?: boolean }[];
  };
  capacity?: {
    model: string;
    total: number;
    remaining?: number;
    source: string;
    calculation: string;
  };
  issues?: string[];
}

export interface SubscriptionActivity {
  runCount: number;
  inputTokens?: string;
  outputTokens?: string;
  lastRunAt?: string;
}

export interface SubscriptionListing {
  drivers: {
    driver: string;
    subscriptions?: SubscriptionRecord[];
    error?: { message: string };
  }[];
}

export const configuredSubscriptionRoster = [
  ['codex', 'Codex'],
  ['claude', 'Claude Code'],
  ['old-codex', 'Old Codex'],
  ['codex-api-credits', 'Codex API Credits'],
  ['kimi', 'Kimi Code'],
  ['minimax', 'Minimax'],
  ['deepseek', 'DeepSeek'],
] as const;

export interface ConfiguredSubscriptionCard {
  driver: string;
  subscription: SubscriptionRecord;
  displayName: string;
  availability?: SubscriptionAvailability;
  unavailableMessage?: string;
}

export interface SubscriptionView {
  connected: boolean;
  orderedCards?: ConfiguredSubscriptionCard[];
  saveUserScore?: (driver: string, account: SubscriptionRecord, score: number) => void;
  loading?: boolean;
  listing?: SubscriptionListing;
  error?: string;
  usageRequests?: Record<string, { pending?: boolean; error?: string }>;
  usageOpening?: string;
  usageOpened?: Pick<SubscriptionRecord, 'createdAt' | 'family'> & { key: string };
  usageLinkErrors?: Record<string, string | undefined>;
  evidenceError?: string;
  nameNotices?: Record<string, string | undefined>;
}

export function subscriptionKey(driver: string, subscription: string): string {
  return JSON.stringify([driver, subscription]);
}

export const subscriptionProviderSlots = [
  ['claude', 'anthropic'], ['codex', 'chatgpt'],
  ['pi', 'chatgpt'], ['pi', 'minimax'], ['pi', 'kimi-coding'], ['pi', 'deepseek'],
  ['pi', 'zai'],
] as const;

export const subscriptionProviderOrder = new Map(
  subscriptionProviderSlots.map(([driver, family], index) => [subscriptionKey(driver, family), index]),
);

export type SubscriptionAvailability = 'stale' | 'unverified';

const vendors = new Map([
  ['anthropic', 'Claude Code'],
  ['chatgpt', 'ChatGPT'],
  ['kimi-coding', 'Kimi Code'],
  ['zai', 'z.ai'],
  ['deepseek', 'DeepSeek'],
  ['minimax', 'MiniMax'],
]);

export function subscriptionVendor(driver: string, family: string): string {
  return driver === 'codex' && family === 'chatgpt' ? 'Codex' : (vendors.get(family) ?? family);
}

/** Local calendar days (rather than 24-hour offsets) keep Tomorrow correct across DST. */
export function formatSubscriptionTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return 'Time unavailable';
  const today = new Date();
  const tomorrow = new Date(today);
  tomorrow.setDate(tomorrow.getDate() + 1);
  const time = new Intl.DateTimeFormat('en-GB', {
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).format(date);
  if (date.toDateString() === today.toDateString()) return time;
  if (date.toDateString() === tomorrow.toDateString()) return 'Tomorrow ' + time;
  const day = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short' }).format(date);
  return day + ', ' + time;
}

export function formatSubscriptionCardTime(value: string): string {
  return formatSubscriptionTime(value);
}
