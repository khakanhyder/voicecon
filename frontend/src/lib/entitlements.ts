/**
 * Subscription entitlements — what the current workspace's plan allows.
 *
 * Mirrors the backend's `app/services/billing/catalog.py`. The server enforces
 * all of this independently; everything here is presentation only, so the UI can
 * disable a button rather than let the user click it into a 402.
 */
import { apiClient } from './api'
import { formatDate } from '@/lib/datetime'

/** Effective subscription status, after the server applies trial expiry. */
export type SubscriptionStatus =
  | 'trialing'
  | 'active'
  | 'past_due'
  | 'grace'
  | 'expired'
  | 'canceled'
  | 'incomplete'

/** Feature keys. A public contract with the backend: add, never rename. */
export const FEATURES = {
  INBOUND_CALLS: 'inbound_calls',
  OUTBOUND_CALLS: 'outbound_calls',
  OUTBOUND_CAMPAIGNS: 'outbound_campaigns',
  SMS: 'sms',
  EMAIL: 'email',
  WORKFLOWS: 'workflows',
  WORKFLOW_SCHEDULING: 'workflow_scheduling',
  CRM_INTEGRATIONS: 'crm_integrations',
  KNOWLEDGE_BASE: 'knowledge_base',
  VIRTUAL_MEETINGS: 'virtual_meetings',
  LEAD_SCORING: 'lead_scoring',
  API_ACCESS: 'api_access',
  CUSTOM_VOICE: 'custom_voice',
  WHITE_LABEL: 'white_label',
  ANALYTICS: 'analytics',
  CALL_RECORDINGS: 'call_recordings',
  WEBHOOKS: 'webhooks',
  /** Buying a number from a carrier. Off during the free trial. */
  PHONE_NUMBER_PURCHASE: 'phone_number_purchase',
} as const

export const LIMITS = {
  AGENTS: 'agents',
  PHONE_NUMBERS: 'phone_numbers',
  KNOWLEDGE_BASES: 'knowledge_bases',
  TEAM_MEMBERS: 'team_members',
  WORKFLOWS: 'workflows',
  API_KEYS: 'api_keys',
  MINUTES: 'minutes_per_month',
  /** Retired 29 Sep 2026 — plans meter minutes only. Kept for old documents. */
  CALLS: 'calls_per_month',
  SMS: 'sms_per_month',
  EMAILS: 'emails_per_month',
  CONCURRENT_CALLS: 'concurrent_calls',
  CUSTOM_VOICES: 'custom_voices',
} as const

/** Per-period allowances. A paid plan bills past them; a trial stops. */
export const USAGE_LIMITS: ReadonlySet<string> = new Set([LIMITS.MINUTES, LIMITS.EMAILS])

export type FeatureKey = (typeof FEATURES)[keyof typeof FEATURES]
export type LimitKey = (typeof LIMITS)[keyof typeof LIMITS]

export const FEATURE_LABELS: Record<string, string> = {
  [FEATURES.INBOUND_CALLS]: 'Inbound calls',
  [FEATURES.OUTBOUND_CALLS]: 'Outbound calls',
  [FEATURES.OUTBOUND_CAMPAIGNS]: 'Outbound campaigns',
  [FEATURES.SMS]: 'SMS messaging',
  [FEATURES.EMAIL]: 'Email sending',
  [FEATURES.WORKFLOWS]: 'Workflows',
  [FEATURES.WORKFLOW_SCHEDULING]: 'Scheduled & triggered workflows',
  [FEATURES.CRM_INTEGRATIONS]: 'CRM, messaging & automation integrations',
  [FEATURES.KNOWLEDGE_BASE]: 'Knowledge base',
  [FEATURES.VIRTUAL_MEETINGS]: 'Virtual meetings & note taking',
  [FEATURES.LEAD_SCORING]: 'Lead scoring & data enrichment',
  [FEATURES.API_ACCESS]: 'Public API access',
  [FEATURES.CUSTOM_VOICE]: 'Custom voices',
  [FEATURES.WHITE_LABEL]: 'White labelling',
  [FEATURES.ANALYTICS]: 'Analytics',
  [FEATURES.CALL_RECORDINGS]: 'Call recordings & transcripts',
  [FEATURES.WEBHOOKS]: 'Webhooks & custom tools',
  [FEATURES.PHONE_NUMBER_PURCHASE]: 'Buying phone numbers',
}

/**
 * Plan flags with no feature behind them yet. They can be toggled in the admin
 * console but nothing in the product uses them, so no pricing card or plan
 * comparison may mention them — not even greyed out as "not included", which
 * reads as "available on a higher plan".
 */
export const UNSHIPPED_FEATURES: ReadonlySet<string> = new Set([
  // Not unbuilt, but not part of any plan either (29 Sep 2026): never listed.
  FEATURES.SMS,
  FEATURES.OUTBOUND_CAMPAIGNS,
  FEATURES.VIRTUAL_MEETINGS,
  FEATURES.LEAD_SCORING,
  FEATURES.WHITE_LABEL,
])

export const LIMIT_LABELS: Record<string, string> = {
  [LIMITS.AGENTS]: 'AI agents',
  [LIMITS.PHONE_NUMBERS]: 'phone numbers',
  [LIMITS.KNOWLEDGE_BASES]: 'knowledge bases',
  [LIMITS.TEAM_MEMBERS]: 'team members',
  [LIMITS.WORKFLOWS]: 'workflows',
  [LIMITS.API_KEYS]: 'API keys',
  [LIMITS.MINUTES]: 'minutes',
  [LIMITS.CALLS]: 'calls',
  [LIMITS.SMS]: 'SMS',
  [LIMITS.EMAILS]: 'emails',
  [LIMITS.CONCURRENT_CALLS]: 'concurrent calls',
  [LIMITS.CUSTOM_VOICES]: 'custom voices',
}

/** Plan names by slug, for copy that names a plan the API only gave a slug for. */
export const PLAN_LABELS: Record<string, string> = {
  starter: 'Starter',
  growth: 'Growth',
  scale: 'Scale',
  agency: 'Agency',
  payg: 'Pay As You Go',
  // Retired launch plans, still held by earlier subscribers.
  'sales-chatbot': 'Sales Chatbot',
  'voice-ai': 'Voice AI',
}

export interface Entitlements {
  status: SubscriptionStatus
  plan_id: string | null
  plan_slug: string | null
  plan_name: string | null
  plan_tier: number
  source: string | null
  billing_period: string | null

  is_live: boolean
  is_read_only: boolean
  is_trial: boolean
  in_grace: boolean
  has_subscription: boolean

  trial_end: string | null
  days_remaining: number | null
  trial_expiring_soon: boolean
  grace_period_end: string | null
  grace_days_remaining: number | null
  current_period_end: string | null
  cancel_at_period_end: boolean

  features: string[]
  limits: Record<string, number>
  usage: Record<string, number>
  overage_allowed: boolean

  /** May this account still start a free trial? One per account, ever. */
  trial_available: boolean
  /** The one free trial has been spent — by this workspace or this person. */
  trial_used: boolean

  /**
   * Calls are paid for from the wallet, not an allowance: Pay As You Go, or a
   * free trial running on free credit (then `trial_credit` is true too).
   */
  prepaid?: boolean
  /** A free trial paying for calls from free credit. Not the Pay As You Go plan. */
  trial_credit?: boolean
  /** Calls are blocked until a card is saved (free trial). */
  card_required?: boolean
  /** The wallet balance; null when the workspace has never had a wallet. */
  wallet_balance?: number | null
  /** Prepaid and under the low-balance threshold, but not empty. */
  wallet_low?: boolean
  /** Prepaid and unable to pay for a call minute: calls are blocked. */
  wallet_empty?: boolean
  /** The paid plan ends at the period end and Pay As You Go takes over. */
  switching_to_prepaid?: boolean
  /** Minutes on a premium AI model count this many times (1 = no difference). */
  premium_multiplier?: number
}

/** The structured body a 402 carries. See `app/core/entitlement_guard.py`. */
export interface EntitlementErrorBody {
  detail: string
  code: 'entitlement_required'
  reason:
    | 'subscription_inactive'
    | 'feature_not_in_plan'
    | 'limit_exceeded'
    | 'read_only'
    /** Pay As You Go: the wallet cannot pay for a call minute. */
    | 'insufficient_balance'
    /** A free trial has not saved a card yet. */
    | 'card_required'
  status: SubscriptionStatus
  current_plan: string | null
  current_plan_name: string | null
  upgrade_url: string
  feature?: string
  feature_label?: string
  limit?: string
  limit_label?: string
  used?: number
  cap?: number
  required_plans?: string[]
  grace_period_end?: string
}

export interface SubscriptionEvent {
  id: string
  event_type: string
  from_status: string | null
  to_status: string | null
  actor_type: string
  created_at: string
  payload: Record<string, unknown>
}

export const entitlementService = {
  async get(refresh = false): Promise<Entitlements> {
    const { data } = await apiClient.get<Entitlements>('/api/v1/billing/entitlements', {
      params: refresh ? { refresh: true } : undefined,
    })
    return data
  },

  async events(limit = 50): Promise<SubscriptionEvent[]> {
    const { data } = await apiClient.get<SubscriptionEvent[]>('/api/v1/billing/events', {
      params: { limit },
    })
    return data
  },

  async startTrial(planId?: string, billingPeriod: 'monthly' | 'yearly' = 'monthly') {
    const { data } = await apiClient.post('/api/v1/billing/trial', {
      plan_id: planId ?? null,
      billing_period: billingPeriod,
    })
    return data
  },

  async changePlan(planId: string) {
    const { data } = await apiClient.post('/api/v1/billing/subscription/change-plan', {
      plan_id: planId,
    })
    return data
  },

  async reactivate() {
    const { data } = await apiClient.post('/api/v1/billing/subscription/reactivate')
    return data
  },

  async cancel(immediate = false) {
    await apiClient.delete('/api/v1/billing/subscription', { params: { immediate } })
  },
}

/** `-1` means unlimited, so a plain `used < cap` comparison would be wrong. */
export function isUnlimited(cap: number | undefined): boolean {
  return cap === -1
}

export function formatCap(cap: number | undefined): string {
  if (cap === undefined) return '0'
  return cap === -1 ? 'Unlimited' : String(cap)
}

/**
 * The one place that turns a status into a banner.
 *
 * Returns at most one banner, highest severity first — stacked billing banners
 * get ignored wholesale, so the rule is one or none. A trial that is not close
 * to running out gets no banner at all.
 */
export type BannerTone = 'info' | 'warning' | 'danger'

export interface BillingBanner {
  tone: BannerTone
  title: string
  body: string
  cta: string
  dismissible: boolean
  key: string
  /** Where the button goes. `wallet` opens the balance card instead of the plans. */
  target?: 'plans' | 'wallet'
}

const usd = (amount: number) =>
  `$${amount.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`

export function billingBanner(ent: Entitlements | null): BillingBanner | null {
  if (!ent) return null

  if (ent.status === 'expired') {
    // `has_subscription` is false only when this workspace has never had a
    // Subscription row at all — never trialed, never paid, never lapsed.
    // That's a different state from one that ran out, and "has ended" reads
    // as alarming and wrong for a workspace someone just switched into for
    // the first time.
    if (!ent.has_subscription) {
      return {
        key: 'no_plan',
        tone: 'warning',
        dismissible: false,
        title: 'Choose a plan to get started',
        body: 'This workspace doesn’t have a plan yet. Everything else works — start a free trial or choose a plan to activate your agents.',
        cta: 'Choose a plan',
      }
    }
    const wasTrial = ent.source === 'trial'
    return {
      key: 'expired',
      tone: 'danger',
      dismissible: false,
      title: wasTrial ? 'Your free trial has ended' : 'Your subscription has ended',
      body: 'Your agents are paused and calls are not being answered. Everything you built is kept — choose a plan to switch it back on.',
      cta: 'Choose a plan',
    }
  }

  if (ent.status === 'canceled') {
    return {
      key: 'canceled',
      tone: 'danger',
      dismissible: false,
      title: 'Your subscription has been cancelled',
      body: 'Your workspace is read-only. Choose a plan to start answering calls again.',
      cta: 'Choose a plan',
    }
  }

  if (ent.in_grace) {
    const days = ent.grace_days_remaining ?? 0
    return {
      key: 'grace',
      tone: 'danger',
      dismissible: false,
      title: 'Your trial has ended',
      body:
        days > 0
          ? `Your agents keep running for ${days} more ${days === 1 ? 'day' : 'days'}, then pause and your phone number is released. Choose a plan to keep them on.`
          : 'Your agents are about to pause and your phone number released. Choose a plan to keep them on.',
      cta: 'Choose a plan',
    }
  }

  // A free trial cannot call until a card is saved. Not dismissible: until
  // then the agents do not answer.
  if (ent.card_required) {
    return {
      key: 'card_required',
      tone: 'warning',
      dismissible: false,
      target: 'wallet',
      title: 'Add a card to start making and taking calls',
      body: `Your free trial includes ${usd(ent.wallet_balance ?? 0)} of call credit. Nothing is charged now; the card is only charged once the credit runs low.`,
      cta: 'Add a card',
    }
  }

  // Pay As You Go. An empty wallet means the product has stopped working, so
  // like the expired banners it cannot be dismissed; running low can.
  if (ent.prepaid && ent.wallet_empty) {
    return {
      key: 'wallet_empty',
      tone: 'danger',
      dismissible: false,
      target: 'wallet',
      title: 'Your balance has run out',
      body: 'Your agents have stopped making and answering calls. Add credit and they start again straight away.',
      cta: 'Add credit',
    }
  }

  if (ent.prepaid && ent.wallet_low) {
    return {
      key: 'wallet_low',
      tone: 'warning',
      dismissible: true,
      target: 'wallet',
      title: 'Your balance is running low',
      body: `You have ${usd(ent.wallet_balance ?? 0)} of credit left. Calls stop when it runs out.`,
      cta: 'Add credit',
    }
  }

  if (ent.status === 'past_due') {
    return {
      key: 'past_due',
      tone: 'warning',
      dismissible: true,
      title: "We couldn't process your payment",
      body: "We'll retry your card over the next few days. Update your payment details to avoid interruption.",
      cta: 'Update payment method',
    }
  }

  // The only banner a trial ever gets. A healthy trial shows nothing: a notice
  // that sits there for weeks is banner blindness by the time it matters, and
  // the countdown stays on the billing page for anyone who wants it. The
  // server decides when "soon" starts (EXPIRING_SOON_DAYS, three days today),
  // so the window moves in one place.
  if (ent.is_trial && ent.trial_expiring_soon) {
    const days = ent.days_remaining ?? 0
    return {
      key: `trial-ending-${days}`,
      tone: 'warning',
      dismissible: true,
      title:
        days <= 1
          ? 'Your free trial ends today'
          : `Your free trial ends in ${days} days`,
      body: 'Add a payment method to keep your phone number, your agents and everything you have built.',
      cta: 'Choose a plan',
    }
  }

  if (ent.cancel_at_period_end && ent.current_period_end && ent.switching_to_prepaid) {
    // Not a cancellation: the customer asked to move to Pay As You Go when the
    // period they paid for ends. Said once, quietly.
    const when = formatDate(ent.current_period_end, { withYear: false, month: 'long' })
    return {
      key: 'switching_to_prepaid',
      tone: 'info',
      dismissible: true,
      target: 'wallet',
      title: `You move to Pay As You Go on ${when}`,
      body:
        (ent.wallet_balance ?? 0) > 0
          ? 'Your current plan runs until then. After that, calls are paid for from your balance.'
          : 'Your current plan runs until then. Add credit before that date so calls keep running.',
      cta: (ent.wallet_balance ?? 0) > 0 ? 'View balance' : 'Add credit',
    }
  }

  if (ent.cancel_at_period_end && ent.current_period_end) {
    const when = formatDate(ent.current_period_end, { withYear: false, month: 'long' })
    return {
      key: 'cancelling',
      tone: 'warning',
      dismissible: true,
      title: `Your subscription ends on ${when}`,
      body: 'You keep full access until then. Reactivate any time before that date.',
      cta: 'Reactivate',
    }
  }

  return null
}
