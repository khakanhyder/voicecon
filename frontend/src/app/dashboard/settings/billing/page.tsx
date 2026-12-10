'use client';

import React, { useState, useEffect } from 'react';
import {
  CreditCard,
  Calendar,
  Download,
  AlertCircle,
  CheckCircle,
  XCircle,
  Clock,
  Phone,
  Mail,
  ExternalLink,
} from 'lucide-react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { apiClient, getErrorMessage } from '@/lib/api';
import { API_ENDPOINTS } from '@/lib/constants';
import { CheckoutModal, type CheckoutPlan } from '@/components/billing/CheckoutModal';
import { entitlementService, FEATURE_LABELS, LIMITS, UNSHIPPED_FEATURES } from '@/lib/entitlements';
import { useEntitlementStore } from '@/store/entitlementStore';
import { billingService } from '@/lib/billing';
import { paygActionFor, planActionFor } from '@/lib/planActions';
import { ENTERPRISE, perMinute, planCardBullets, splitPlans, yearlySavingPercent } from '@/lib/pricing';
import { WALLET_TRANSACTIONS_KEY, formatMoney, useWallet } from '@/lib/wallet';
import { PaygPlanCard } from '@/components/billing/PaygPlanCard';
import { TopUpModal } from '@/components/billing/TopUpModal';
import { AddCardModal } from '@/components/billing/AddCardModal';
import { WALLET_CARD_ID, WalletCard } from '@/components/billing/WalletCard';
import { useQueryClient } from '@tanstack/react-query';

import { useConfirm } from '@/hooks/use-confirm';
import { formatDate as formatDay } from '@/lib/datetime';
import { PLAN_CARDS_ID, PLANS_HASH, scrollToPlanCards } from '@/lib/billingNav';
import { BillingOwnerNotice, useBillingAccess } from '@/components/billing/BillingOwnerNotice';

interface SubscriptionPlan {
  id: string;
  slug: string | null;
  tier: number;
  name: string;
  description: string;
  price_monthly: number;
  price_yearly: number | null;
  included_minutes: number;
  included_calls: number;
  max_agents: number;
  max_phone_numbers: number;
  max_knowledge_bases: number;
  overage_rate_per_minute: number;
  overage_rate_per_call: number;
  features: Record<string, any>;
  entitlements: {
    features?: Record<string, boolean>;
    limits?: Record<string, number>;
    /** Present on the Pay As You Go plan only. */
    billing?: { mode?: string; per_minute?: number; number_monthly_fee?: number; topup_min?: number; topup_presets?: number[] };
  };
  trial_days: number;
  is_trialable: boolean;
  is_active: boolean;
  is_public: boolean;
}

interface Subscription {
  id: string;
  plan_id: string;
  plan_name: string;
  status: string;
  billing_period: string;
  current_period_start: string;
  current_period_end: string;
  trial_end: string | null;
  scheduled_plan_id?: string | null;
  scheduled_plan_name?: string | null;
  canceled_at: string | null;
  current_period_minutes: number;
  current_period_calls: number;
}

interface Usage {
  minutes_used: number;
  minutes_included: number;
  minutes_overage: number;
  calls_used: number;
  calls_included: number;
  calls_overage: number;
  estimated_overage_cost: number;
  /** False on a trial: usage stops at the allowance instead of overflowing. */
  overage_allowed?: boolean;
  overage_rate_per_minute?: number;
  /** Minutes on a premium AI model count this many times (1 = no difference). */
  premium_multiplier?: number;
  /** Pay As You Go: no allowance; minutes are paid from the balance. */
  prepaid?: boolean;
  rate_per_minute?: number;
  period_spend?: number;
}

interface Invoice {
  id: string;
  invoice_number: string;
  status: string;
  amount_due: number;
  amount_paid: number;
  total: number;
  period_start: string;
  period_end: string;
  due_date: string | null;
  paid_at: string | null;
  invoice_pdf: string | null;
  hosted_invoice_url: string | null;
}

/** One usage counter; a bar only when there is an allowance to fill. */
function UsageTile({
  icon,
  label,
  used,
  included,
  unit,
  note,
}: {
  icon: React.ReactNode;
  label: string;
  used: number;
  included: number;
  unit: string;
  note?: string;
}) {
  const capped = included > 0;
  const ratio = capped ? used / included : 0;
  const bar = ratio >= 1 ? 'bg-red-500' : ratio >= 0.8 ? 'bg-amber-500' : 'bg-[#106959]';
  return (
    <div className="rounded-xl border border-slate-200 bg-[#0F6A590A] p-4">
      <div className="flex items-center gap-2">
        {icon}
        <span className="font-medium font-poppins text-[#000000]">{label}</span>
      </div>
      <p className="mt-2 text-[26px] font-bold font-poppins leading-none text-[#000000]">
        {used.toLocaleString('en-US')}
        {capped && (
          <span className="ml-1 text-[14px] font-medium text-black/50">
            / {included.toLocaleString('en-US')}
          </span>
        )}
      </p>
      {capped && (
        <div className="mt-3 h-2 w-full overflow-hidden rounded-full bg-slate-200">
          <div className={`h-full rounded-full ${bar}`} style={{ width: `${Math.min(100, ratio * 100)}%` }} />
        </div>
      )}
      <p className="mt-1.5 text-[12px] font-poppins text-black/50">
        {note ??
          (capped
            ? `${unit} used this period`
            : included === 0
              ? `not included in your plan`
              : `${unit} used this period · unlimited on your plan`)}
      </p>
    </div>
  );
}

function Skeleton({ className }: { className?: string }) {
  return <div className={`animate-pulse bg-gray-200 rounded ${className}`} />;
}

export default function BillingPage() {
  const { confirm, ConfirmDialog } = useConfirm();
  const [billingPeriod, setBillingPeriod] = useState<'monthly' | 'yearly'>('monthly');
  const [loading, setLoading] = useState(true);
  const [plans, setPlans] = useState<SubscriptionPlan[]>([]);
  const [subscription, setSubscription] = useState<Subscription | null>(null);
  const [usage, setUsage] = useState<Usage | null>(null);
  const [invoices, setInvoices] = useState<Invoice[]>([]);
  const [actionBusy, setActionBusy] = useState(false);
  const [checkoutPlan, setCheckoutPlan] = useState<CheckoutPlan | null>(null);
  const [openingPortal, setOpeningPortal] = useState(false);
  // Admins see this page (billing:read) but only the owner may change the plan.
  const { canManage } = useBillingAccess();

  // The Pay As You Go balance. `topUp` is the open top-up dialog; `activate`
  // when that top-up is also what starts the plan.
  const queryClient = useQueryClient();
  const { data: wallet, refetch: refetchWallet, isFetching: walletFetching } = useWallet();
  const [topUp, setTopUp] = useState<{ activate: boolean } | null>(null);
  // The "add a card" dialog: a free trial needs a saved card before calling.
  const [addingCard, setAddingCard] = useState(false);

  const entitlements = useEntitlementStore((s) => s.entitlements);
  const refreshEntitlements = useEntitlementStore((s) => s.refresh);
  // -1 is unlimited and 0 is "not on this plan"; neither has a bar to show.
  const emailCap = entitlements?.limits?.[LIMITS.EMAILS] ?? 0;

  const fetchAll = async () => {
    setLoading(true);
    const [plansRes, subRes, usageRes, invRes] = await Promise.allSettled([
      apiClient.get<SubscriptionPlan[]>(API_ENDPOINTS.BILLING_PLANS),
      apiClient.get<Subscription | null>(API_ENDPOINTS.BILLING_SUBSCRIPTION),
      apiClient.get<Usage>(API_ENDPOINTS.BILLING_USAGE),
      apiClient.get<Invoice[]>(API_ENDPOINTS.BILLING_INVOICES),
      refreshEntitlements(),
    ]);

    if (plansRes.status === 'fulfilled') setPlans(plansRes.value.data);
    setSubscription(subRes.status === 'fulfilled' ? subRes.value.data : null);
    setUsage(usageRes.status === 'fulfilled' ? usageRes.value.data : null);
    if (invRes.status === 'fulfilled') setInvoices(invRes.value.data);
    setLoading(false);
  };

  useEffect(() => {
    fetchAll();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /**
   * Move an existing *paid* subscription to a different plan.
   *
   * Upgrades apply immediately; downgrades are scheduled for the end of the
   * period the customer already paid for. A downgrade the workspace doesn't fit
   * comes back as a 409 listing what's over the limit — we surface that rather
   * than deleting anything to make it fit.
   */
  const switchPlan = async (planId: string) => {
    setActionBusy(true);
    try {
      const updated = await entitlementService.changePlan(planId);
      const target = plans.find((p) => p.id === planId);
      const isUpgrade = (target?.tier ?? 0) >= (currentPlan?.tier ?? 0);
      toast.success(
        planId === subscription?.plan_id
          ? `Scheduled change cancelled — you stay on ${target?.name ?? 'your plan'}`
          : isUpgrade
            ? 'Plan upgraded — the new limits are active now'
            : `Downgrade scheduled for ${formatDate(updated.current_period_end)}`
      );
      await fetchAll();
    } catch (err: any) {
      const body = err?.response?.data;
      if (body?.code === 'downgrade_blocked' || body?.detail?.code === 'downgrade_blocked') {
        const payload = body.code ? body : body.detail;
        const lines = (payload.conflicts ?? [])
          .map((c: any) => `${c.current} ${c.label} (max ${c.allowed})`)
          .join(', ');
        toast.error(`${payload.detail} You have ${lines}.`, { duration: 8000 });
      } else {
        toast.error(getErrorMessage(err));
      }
    } finally {
      setActionBusy(false);
    }
  };

  const cancelSubscription = async () => {
    // A card-free trial has no paid period to run out: ending it is immediate.
    const endingTrial = !!entitlements?.is_trial;
    const ok = await confirm({
      title: endingTrial ? 'End free trial' : 'Cancel Subscription',
      description: endingTrial
        ? 'End your free trial now? Your agents stop and the workspace becomes read-only straight away. A trial cannot be restarted.'
        : 'Cancel your subscription at the end of the current period? You keep access until then.',
      confirmText: endingTrial ? 'End trial' : 'Cancel Subscription',
      cancelText: endingTrial ? 'Keep trial' : 'Keep Subscription',
      isDestructive: true,
    });
    if (!ok) return;
    setActionBusy(true);
    try {
      await entitlementService.cancel();
      toast.success(
        endingTrial
          ? 'Free trial ended'
          : 'Subscription cancelled — you keep access until the period ends'
      );
      await fetchAll();
    } catch (err) {
      toast.error(getErrorMessage(err));
    } finally {
      setActionBusy(false);
    }
  };

  const reactivateSubscription = async () => {
    setActionBusy(true);
    try {
      await entitlementService.reactivate();
      toast.success('Subscription reactivated');
      await fetchAll();
    } catch (err) {
      toast.error(getErrorMessage(err));
    } finally {
      setActionBusy(false);
    }
  };

  /**
   * Choosing a plan.
   *
   * A workspace a provider already bills (Stripe or Polar) switches in place —
   * change-plan goes to whichever provider the subscription lives on. A trial,
   * a staff comp, a lapsed trial or an expired subscription has nothing to
   * charge, so it goes through checkout; the backend converts the existing
   * subscription rather than creating a second one.
   */
  const providerBilled = entitlements?.source === 'stripe' || entitlements?.source === 'polar';
  const needsCheckout = !subscription || !providerBilled;

  const choosePlan = (plan: SubscriptionPlan) => {
    if (!needsCheckout) {
      switchPlan(plan.id);
      return;
    }
    setCheckoutPlan({
      id: plan.id,
      name: plan.name,
      price_monthly: plan.price_monthly,
      price_yearly: plan.price_yearly,
      trial_days: plan.trial_days,
    });
  };

  const scrollToPlans = () => {
    scrollToPlanCards();
  };

  const refreshWallet = async () => {
    await Promise.all([
      refetchWallet(),
      queryClient.invalidateQueries({ queryKey: WALLET_TRANSACTIONS_KEY }),
    ]);
  };

  /**
   * Moving a paid subscription to Pay As You Go. The period already paid for
   * runs out first, so this only queues the move; nothing is charged and the
   * current plan keeps working until then.
   */
  const switchToPayg = async (plan: SubscriptionPlan) => {
    const when = subscription ? formatDate(subscription.current_period_end) : null;
    const ok = await confirm({
      title: `Switch to ${plan.name}`,
      description: `Your ${subscription?.plan_name ?? 'current'} plan stays active until ${
        when ?? 'the end of the period you paid for'
      } and will not renew. From then on there is no monthly fee and calls cost ${perMinute(
        plan.entitlements?.billing?.per_minute ?? 0
      )} a minute from your balance. Add credit before that date so calls keep running.`,
      confirmText: `Switch to ${plan.name}`,
      cancelText: 'Keep my plan',
    });
    if (!ok) return;
    setActionBusy(true);
    try {
      await entitlementService.changePlan(plan.id);
      toast.success(`You move to ${plan.name}${when ? ` on ${when}` : ' when your paid period ends'}`);
      await Promise.all([fetchAll(), refreshWallet()]);
    } catch (err: any) {
      const body = err?.response?.data;
      const payload = body?.code ? body : body?.detail;
      if (payload?.code === 'downgrade_blocked') {
        const lines = (payload.conflicts ?? [])
          .map((c: any) => `${c.current} ${c.label} (max ${c.allowed})`)
          .join(', ');
        toast.error(`${payload.detail} You have ${lines}.`, { duration: 8000 });
      } else {
        toast.error(getErrorMessage(err));
      }
    } finally {
      setActionBusy(false);
    }
  };

  // Arriving with #wallet (from the "Add credit" banner or an email): scroll to
  // the balance once it has rendered.
  const walletShown =
    !!wallet?.available && (wallet.on_plan || !!wallet.switching_at || wallet.balance !== 0);
  useEffect(() => {
    if (loading || !walletShown || window.location.hash !== `#${WALLET_CARD_ID}`) return;
    const id = requestAnimationFrame(() =>
      document.getElementById(WALLET_CARD_ID)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    );
    // Sent here by "Add a card" (banner or blocked call): open the form too.
    if (wallet?.card_required && canManage) setAddingCard(true);
    return () => cancelAnimationFrame(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loading, walletShown]);

  // Arriving with #plans (from the "Choose a plan" banner elsewhere): wait for
  // the data so the cards exist and the layout has settled, then scroll to them.
  useEffect(() => {
    if (loading || window.location.hash !== PLANS_HASH) return;
    const id = requestAnimationFrame(scrollToPlanCards);
    return () => cancelAnimationFrame(id);
  }, [loading]);

  const getStatusColor = (status: string) => {
    switch (status) {
      case 'active':
      case 'paid':
        return 'text-green-600 bg-green-100';
      case 'trialing':
        return 'text-blue-600 bg-blue-100';
      case 'past_due':
      case 'grace':
        return 'text-amber-700 bg-amber-100';
      case 'expired':
        return 'text-red-600 bg-red-100';
      case 'canceled':
        return 'text-gray-600 bg-gray-100';
      default:
        return 'text-gray-600 bg-gray-100';
    }
  };

  const STATUS_LABELS: Record<string, string> = {
    trialing: 'FREE TRIAL',
    active: 'ACTIVE',
    past_due: 'PAYMENT FAILED',
    grace: 'TRIAL ENDED',
    expired: 'EXPIRED',
    canceled: 'CANCELLED',
  };

  const formatDate = (dateString: string) =>
    formatDay(dateString);

  const currentPlan = plans.find((p) => p.id === subscription?.plan_id);
  // Subscriptions are the row of cards; Pay As You Go is a card of its own.
  const { subscriptions: visiblePlans, prepaid: paygPlan } = splitPlans(
    plans.filter((p) => p.is_active && p.is_public)
  );
  // On the Pay As You Go *plan*. A free trial also pays from its wallet
  // (`prepaid`), but it is still a trial.
  const onPayg = !!entitlements?.prepaid && !entitlements?.trial_credit;
  const switchingToPayg = !!entitlements?.switching_to_prepaid;
  const yearlySaving = yearlySavingPercent(visiblePlans);
  const bulletsByPlanId: Record<string, string[]> = Object.fromEntries(
    planCardBullets(visiblePlans).map((lines, i) => [visiblePlans[i].id, lines])
  );

  return (
    <div className="space-y-6">
        {/* Header */}


        {/* Current Subscription */}
        <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-[0_4px_20px_-4px_rgba(16,105,89,0.1)]">
          <div className="flex items-center justify-between mb-6">
            <div>
              <h2 className="text-[20px] font-bold font-poppins text-[#000000]">Current Plan</h2>
              <p className="text-[14px] font-poppins text-black/60 mt-1">Your active subscription</p>
            </div>
            {loading ? (
              <Skeleton className="w-20 h-7" />
            ) : entitlements?.has_subscription ? (
              // The *effective* status, which accounts for a trial that has
              // ended since the row was last written.
              <span
                className={`px-3 py-1 text-sm font-semibold rounded ${getStatusColor(
                  entitlements.status
                )}`}
              >
                {STATUS_LABELS[entitlements.status] ?? entitlements.status.toUpperCase()}
              </span>
            ) : null}
          </div>

          {loading ? (
            <div className="grid grid-cols-1 md:grid-cols-3 gap-6 mb-6">
              {[1, 2, 3].map((i) => (
                <div key={i} className="space-y-2">
                  <Skeleton className="h-4 w-24" />
                  <Skeleton className="h-8 w-32" />
                  <Skeleton className="h-4 w-20" />
                </div>
              ))}
            </div>
          ) : subscription ? (
            <div className="grid grid-cols-1 md:grid-cols-3 gap-6 mb-6">
              <div>
                <div className="text-[14px] font-poppins text-black/60 mb-1">Plan</div>
                <div className="text-[24px] font-bold font-poppins text-[#106959]">
                  {subscription.plan_name}
                  {entitlements?.is_trial && <span className="ml-2 text-[14px] text-amber-600 font-semibold">(Free Trial)</span>}
                </div>
                {currentPlan && !entitlements?.is_trial && (
                  <div className="text-[14px] font-poppins text-black/60">
                    {onPayg
                      ? `${perMinute(usage?.rate_per_minute ?? currentPlan.entitlements?.billing?.per_minute ?? 0)} a minute, no monthly fee`
                      : subscription.billing_period === 'yearly' && currentPlan.price_yearly
                        ? `$${currentPlan.price_yearly}/year`
                        : `$${currentPlan.price_monthly}/month`}
                  </div>
                )}
                {subscription.scheduled_plan_name && (
                  <div className="text-[12px] font-poppins text-amber-700 mt-1">
                    Switching to {subscription.scheduled_plan_name} on{' '}
                    {formatDate(subscription.current_period_end)}
                  </div>
                )}
              </div>
              <div>
                <div className="text-[14px] font-poppins text-black/60 mb-1">
                  {entitlements?.is_trial ? 'Trial period' : onPayg ? 'Usage period' : 'Current Period'}
                </div>
                <div className="text-[14px] font-medium font-poppins text-[#000000]">
                  {formatDate(subscription.current_period_start)} -{' '}
                  {formatDate(subscription.current_period_end)}
                </div>
                <div className="text-[12px] font-poppins text-black/50 mt-1 flex items-center gap-1">
                  <Calendar className="w-3 h-3" />
                  {entitlements?.status === 'grace'
                    ? `Trial ended — agents pause in ${entitlements.grace_days_remaining ?? 0} ${
                        entitlements.grace_days_remaining === 1 ? 'day' : 'days'
                      }`
                    : entitlements?.status === 'trialing'
                    ? `${entitlements.days_remaining ?? 0} ${
                        entitlements.days_remaining === 1 ? 'day' : 'days'
                      } left`
                    : entitlements?.status === 'expired'
                      ? 'Ended'
                      : onPayg
                        ? 'Nothing renews: you only pay for what you use'
                        : entitlements?.cancel_at_period_end
                          ? `Ends ${formatDate(subscription.current_period_end)}`
                          : `Renews ${formatDate(subscription.current_period_end)}`}
                </div>
              </div>
              <div>
                <div className="text-[14px] font-poppins text-black/60 mb-1">
                  {onPayg ? 'Balance' : 'Billing Period'}
                </div>
                <div className="flex items-center gap-2">
                  <CreditCard className="w-4 h-4 text-black/40" />
                  <span className="text-[14px] font-medium font-poppins text-[#000000] capitalize">
                    {onPayg ? formatMoney(wallet?.balance ?? entitlements?.wallet_balance ?? 0) : subscription.billing_period}
                  </span>
                </div>
                {/* A queued move to Pay As You Go is not a cancellation; the
                    "Switching to…" line beside the plan name already says it. */}
                {subscription.canceled_at && !entitlements?.is_trial && !switchingToPayg && !onPayg && (
                  <div className="text-xs text-red-600 mt-1">
                    Cancels {formatDate(subscription.current_period_end)}
                  </div>
                )}
              </div>
            </div>
          ) : (
            <div className="py-8 text-center text-gray-500">
              <p className="mb-4">No active subscription found.</p>
              <p className="mb-4 text-sm">Choose a plan below to get started.</p>
              <Button onClick={scrollToPlans}>{canManage ? 'Choose a plan' : 'View plans'}</Button>
            </div>
          )}

          <BillingOwnerNotice className="mb-4" />

          {subscription && canManage && (
            <div className="flex flex-wrap gap-3">
              <Button variant="outline" onClick={scrollToPlans} disabled={actionBusy}>
                {needsCheckout && !onPayg ? 'Choose a plan' : 'Change Plan'}
              </Button>

              {/* Card, receipts and invoices live with the provider that bills
                  this subscription (Stripe or Polar), not with this app. */}
              {(entitlements?.source === 'stripe' || entitlements?.source === 'polar') && (
                <Button
                  variant="outline"
                  disabled={actionBusy || openingPortal}
                  onClick={async () => {
                    setOpeningPortal(true);
                    try {
                      await billingService.openPortal();
                    } catch (err) {
                      toast.error(getErrorMessage(err));
                      setOpeningPortal(false);
                    }
                  }}
                >
                  <ExternalLink className="mr-1.5 h-4 w-4" />
                  {openingPortal ? 'Opening…' : 'Manage billing'}
                </Button>
              )}

              {onPayg && (
                <Button
                  className="bg-[#106959] text-white hover:bg-[#0c5044]"
                  onClick={() => setTopUp({ activate: false })}
                  disabled={actionBusy || !wallet}
                >
                  Add credit
                </Button>
              )}

              {entitlements?.cancel_at_period_end && entitlements.is_live ? (
                <Button onClick={reactivateSubscription} disabled={actionBusy}>
                  {switchingToPayg ? `Stay on ${subscription.plan_name}` : 'Reactivate subscription'}
                </Button>
              ) : (
                // Nothing to end once a trial is already over (grace), and
                // nothing to cancel on Pay As You Go: there is no recurring
                // charge, and unused credit simply stays.
                entitlements?.is_live &&
                !onPayg &&
                entitlements.status !== 'grace' && (
                  <Button
                    variant="outline"
                    className="text-red-600 border-red-200 hover:bg-red-50"
                    onClick={cancelSubscription}
                    disabled={actionBusy}
                  >
                    {entitlements.is_trial ? 'End trial' : 'Cancel Subscription'}
                  </Button>
                )
              )}
            </div>
          )}

          {/* Read-only accounts keep every screen — this explains why nothing
              can be changed, instead of leaving buttons that silently fail. */}
          {entitlements?.is_read_only && entitlements.has_subscription && (
            <div className="mt-4 flex items-start gap-3 rounded-lg border border-red-200 bg-red-50 p-4">
              <AlertCircle className="mt-0.5 h-5 w-5 flex-shrink-0 text-red-600" />
              <div className="text-sm text-red-900">
                <p className="font-semibold">This workspace is read-only</p>
                <p className="mt-1 text-red-800">
                  Your agents are paused and calls aren&apos;t being answered. Everything
                  you built is kept and stays exportable — choose a plan below to switch
                  it back on.
                </p>
              </div>
            </div>
          )}
        </div>

        {/* Pay As You Go balance */}
        {wallet && walletShown && (
          <WalletCard
            wallet={wallet}
            refreshing={walletFetching}
            onTopUp={() => setTopUp({ activate: false })}
            onAddCard={wallet.auto_recharge.supported ? () => setAddingCard(true) : undefined}
            onChanged={async () => {
              await Promise.all([refreshWallet(), refreshEntitlements()]);
            }}
          />
        )}

        {/* Usage This Period */}
        <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-[0_4px_20px_-4px_rgba(16,105,89,0.1)]">
          <div className="mb-6">
            <h2 className="text-[20px] font-bold font-poppins text-[#000000]">
              {entitlements?.is_trial ? 'Trial Usage' : 'Usage This Period'}
            </h2>
            <p className="text-[14px] font-poppins text-black/60 mt-1">
              {usage?.prepaid
                ? `Every call minute costs ${perMinute(usage.rate_per_minute ?? 0)} from your balance`
                : usage && usage.minutes_included >= 0
                ? usage.overage_allowed
                  ? `Minutes past your allowance are billed at ${perMinute(usage.overage_rate_per_minute ?? 0)} each`
                  : 'Calls stop when the allowance is used up — choose a plan for more'
                : 'What your workspace has used since the period started'}
              {usage && (usage.premium_multiplier ?? 1) > 1 && (
                <>
                  {'. '}
                  Calls on a premium AI model (GPT-5.5, GPT-4o, Claude Sonnet or Opus) count {usage.premium_multiplier}× their minutes.
                </>
              )}
            </p>
          </div>

          {loading ? (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
              {[1, 2].map((i) => (
                <div key={i} className="space-y-3">
                  <div className="flex justify-between">
                    <Skeleton className="h-5 w-28" />
                    <Skeleton className="h-5 w-20" />
                  </div>
                  <Skeleton className="h-2 w-full rounded-full" />
                </div>
              ))}
            </div>
          ) : usage ? (
            <div className={`grid grid-cols-1 gap-6 ${emailCap > 0 ? 'md:grid-cols-3' : 'md:grid-cols-2'}`}>
              <UsageTile
                icon={<Clock className="w-5 h-5 text-[#106959]" />}
                label="Call Minutes"
                used={usage.minutes_used}
                included={usage.minutes_included}
                unit="minutes"
                note={
                  usage.prepaid
                    ? `${formatMoney(usage.period_spend ?? 0)} spent on calls this period`
                    : undefined
                }
              />
              <UsageTile
                icon={<Phone className="w-5 h-5 text-[#106959]" />}
                label="Total Calls"
                used={usage.calls_used}
                included={-1}
                unit="calls"
                note="Calls aren't limited — plans are metered in minutes"
              />
              {/* Only when the plan caps emails: an unlimited or absent allowance
                  has nothing to fill. This used to sit in the sidebar. */}
              {emailCap > 0 && (
                <UsageTile
                  icon={<Mail className="w-5 h-5 text-[#106959]" />}
                  label="Emails"
                  used={entitlements?.usage?.[LIMITS.EMAILS] ?? 0}
                  included={emailCap}
                  unit="emails"
                />
              )}
            </div>
          ) : (
            <p className="text-gray-500 text-sm">No usage data available.</p>
          )}

          {usage && usage.minutes_overage > 0 && (
            <div className="mt-6 p-4 bg-yellow-50 border border-yellow-200 rounded-lg">
              <div className="flex items-start gap-3">
                <AlertCircle className="w-5 h-5 text-yellow-600 flex-shrink-0 mt-0.5" />
                <div>
                  <h4 className="text-sm font-semibold text-yellow-900 mb-1">
                    {usage.overage_allowed ? 'Estimated Overage Charges' : 'Minute allowance used up'}
                  </h4>
                  <p className="text-sm text-yellow-800">
                    {usage.overage_allowed
                      ? `You've used ${usage.minutes_overage} minutes past your allowance this period. $${usage.estimated_overage_cost.toFixed(2)} will be added to your next invoice.`
                      : 'New calls are declined until you choose a plan.'}
                  </p>
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Available Plans */}
        <div id="available-plans" className="rounded-2xl border border-slate-200 bg-white p-6 shadow-[0_4px_20px_-4px_rgba(16,105,89,0.1)]">
          <div className="flex flex-col items-center justify-center mb-8 pt-4 gap-5 text-center">
            <div>
              <h2 className="text-[24px] font-bold font-poppins text-[#000000]">Available Plans</h2>
              <p className="text-[14px] font-poppins text-black/60 mt-1">Choose the plan that fits your needs</p>
            </div>
            <div className="flex items-center justify-center gap-2 bg-[#0F6A590A] border border-slate-200 rounded-lg p-1">
              <button
                onClick={() => setBillingPeriod('monthly')}
                className={`px-6 py-2.5 rounded-md text-sm font-semibold transition-all ${
                  billingPeriod === 'monthly'
                    ? 'bg-white text-[#106959] shadow-sm ring-1 ring-black/5'
                    : 'text-gray-600 hover:text-gray-900'
                }`}
              >
                Monthly
              </button>
              <button
                onClick={() => setBillingPeriod('yearly')}
                className={`px-6 py-2.5 rounded-md text-sm font-semibold transition-all flex items-center gap-1.5 ${
                  billingPeriod === 'yearly'
                    ? 'bg-white text-[#106959] shadow-sm ring-1 ring-black/5'
                    : 'text-gray-600 hover:text-gray-900'
                }`}
              >
                Yearly
                {yearlySaving > 0 && (
                  <span className="text-[10px] font-bold tracking-wide uppercase px-2 py-0.5 rounded-full bg-green-100 text-green-700">Save {yearlySaving}%</span>
                )}
              </button>
            </div>
          </div>

          {/* Scroll target for every "Choose a plan" button — see lib/billingNav. */}
          <div id={PLAN_CARDS_ID} className="scroll-mt-6" />
          <BillingOwnerNotice className="mb-5" />
          {loading ? (
            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-5">
              {[1, 2, 3, 4].map((i) => (
                <div key={i} className="w-full border border-slate-200 rounded-[10px] p-6 space-y-4">
                  <Skeleton className="h-6 w-28" />
                  <Skeleton className="h-4 w-40" />
                  <Skeleton className="h-12 w-24" />
                  <div className="space-y-2">
                    {[1, 2, 3, 4].map((j) => (
                      <Skeleton key={j} className="h-4 w-full" />
                    ))}
                  </div>
                  <Skeleton className="h-10 w-full mt-auto" />
                </div>
              ))}
            </div>
          ) : visiblePlans.length > 0 ? (
            <>
            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-5">
              {visiblePlans
                .map((plan) => {
                  // One rule for every card, from lib/planActions.
                  const action = planActionFor({
                    planId: plan.id,
                    planTier: plan.tier,
                    currentPlanId: subscription?.plan_id,
                    currentTier: entitlements?.plan_tier ?? currentPlan?.tier,
                    isLive: !!entitlements?.is_live,
                    isTrial: !!entitlements?.is_trial,
                    hasScheduledChange: !!subscription?.scheduled_plan_id,
                  });
                  return (
                  <div
                    key={plan.id}
                    className={`w-full flex flex-col rounded-[10px] border p-6 transition-all bg-white relative top-0 hover:-top-1 ${
                      plan.id === subscription?.plan_id
                        ? 'border-[#106959] bg-[#0F6A590A] shadow-sm'
                        : plan.features?.popular === true
                          ? 'border-[#106959]/60 shadow-[0_4px_20px_-4px_rgba(16,105,89,0.18)] hover:border-[#106959]'
                          : 'border-slate-200 hover:border-[#106959] hover:shadow-[0_4px_20px_-4px_rgba(16,105,89,0.1)]'
                    }`}
                  >
                    {plan.features?.popular === true && (
                      <span className="absolute -top-3 left-6 rounded-full bg-[#106959] px-3 py-1 text-[11px] font-bold uppercase tracking-[0.08em] text-white">
                        Most popular
                      </span>
                    )}
                    <div className="mb-4">
                      <h3 className="text-[20px] font-bold font-poppins text-[#000000]">{plan.name}</h3>
                      <p className="text-[13px] font-poppins text-black/60 mt-2">{plan.description}</p>
                    </div>

                    <div className="mb-6">
                      <div className="flex items-baseline gap-2">
                        <span className="text-[40px] font-bold text-[#000000] font-poppins">
                          $
                          {billingPeriod === 'monthly' || !plan.price_yearly
                            ? plan.price_monthly
                            : Math.round((plan.price_yearly / 12) * 10) / 10}
                        </span>
                        <span className="text-gray-500 font-medium text-sm">/month</span>
                      </div>
                      {billingPeriod === 'yearly' && plan.price_yearly && (
                        <p className="text-[12px] font-medium text-[#106959] mt-1 bg-green-50 w-fit px-2 py-0.5 rounded">
                          Billed ${plan.price_yearly} annually
                        </p>
                      )}
                      {billingPeriod === 'yearly' && plan.price_yearly == null && (
                        <p className="text-[12px] text-black/50 mt-1">
                          Billed monthly — yearly billing isn&apos;t offered on this plan.
                        </p>
                      )}
                    </div>

                    <div className="space-y-3.5 mb-8 flex-1">
                      {/* Built from the admin's live limits, features and bullet
                          points — the same copy the landing page and onboarding show. */}
                      {(bulletsByPlanId[plan.id] ?? []).map((line) => (
                        <div
                          key={line}
                          className="flex items-start gap-2.5 text-[14px] text-gray-700 font-poppins"
                        >
                          <CheckCircle className="w-[18px] h-[18px] text-[#106959] mt-0.5 flex-shrink-0" />
                          <span className="leading-tight">{line}</span>
                        </div>
                      ))}

                      {/* Capabilities this plan does NOT include, shown greyed
                          out rather than hidden — a feature nobody can see is a
                          feature nobody upgrades for. */}
                      {Object.entries(plan.entitlements?.features ?? {})
                        .filter(([, enabled]) => !enabled)
                        .filter(([key]) => FEATURE_LABELS[key] && !UNSHIPPED_FEATURES.has(key))
                        .map(([key]) => (
                          <div
                            key={key}
                            className="flex items-start gap-2.5 text-[14px] text-gray-400 font-poppins"
                          >
                            <XCircle className="w-[18px] h-[18px] text-gray-300 mt-0.5" />
                            <span className="leading-tight line-through decoration-gray-300">
                              {FEATURE_LABELS[key]}
                            </span>
                          </div>
                        ))}
                    </div>

                    {action === 'keep' ? (
                      // A downgrade is queued: picking the current plan again keeps it.
                      <Button
                        variant="outline"
                        className="w-full h-[45px] font-poppins text-sm rounded-[8px]"
                        onClick={() => switchPlan(plan.id)}
                        disabled={actionBusy || !canManage}
                      >
                        Keep {plan.name}
                      </Button>
                    ) : action === 'current' ? (
                      <Button disabled className="w-full h-[45px] font-poppins text-sm rounded-[8px]">
                        Current Plan
                      </Button>
                    ) : action === 'included' ? (
                      // Below the plan already being paid for: nothing to buy here.
                      <Button
                        disabled
                        variant="outline"
                        className="w-full h-[45px] font-poppins text-sm rounded-[8px]"
                      >
                        Included in your plan
                      </Button>
                    ) : !canManage ? (
                      // The API would refuse it (403); say why before a card is typed.
                      <Button
                        disabled
                        variant="outline"
                        className="w-full h-[45px] font-poppins text-sm rounded-[8px]"
                      >
                        Owner only
                      </Button>
                    ) : (
                      <Button
                        className="w-full h-[45px] font-poppins text-sm rounded-[8px] bg-[#106959] hover:bg-[#0c5044] text-white shadow-sm"
                        onClick={() => choosePlan(plan)}
                        disabled={actionBusy}
                      >
                        {action === 'subscribe'
                          ? `Subscribe to ${plan.name}`
                          : action === 'get_started'
                            ? 'Get Started'
                            : `Upgrade to ${plan.name}`}
                      </Button>
                    )}

                    {plan.id === subscription?.plan_id && entitlements?.is_trial && canManage && (
                      <p className="mt-2 text-center text-[12px] text-black/50 font-poppins">
                        You&apos;re trialling this plan. Subscribe to keep it — trial
                        limits on agents, numbers and team members lift once you do.
                      </p>
                    )}

                  </div>
                  );
                })}
            </div>

            {/* Pay As You Go: no monthly price, so a card of its own. */}
            {paygPlan && (
              <PaygPlanCard
                className="mt-5"
                plan={paygPlan}
                action={paygActionFor({
                  onPlan: onPayg,
                  switching: switchingToPayg,
                  providerBilled: !!providerBilled && !!entitlements?.is_live,
                })}
                periodEnd={subscription?.current_period_end}
                currentPlanName={subscription?.plan_name}
                canManage={canManage}
                busy={actionBusy || !wallet}
                onTopUp={(activate) => setTopUp({ activate })}
                onSwitch={() => switchToPayg(paygPlan)}
                onStay={reactivateSubscription}
              />
            )}

            {/* Enterprise is sold by contract, so it has no checkout. */}
            <div className="mt-5 flex flex-col gap-4 rounded-[10px] border border-slate-200 bg-[#0F6A590A] p-6 md:flex-row md:items-center md:justify-between">
              <div>
                <h3 className="text-[18px] font-bold font-poppins text-[#000000]">
                  {ENTERPRISE.name} <span className="ml-1 text-[14px] font-semibold text-black/50">{ENTERPRISE.price} pricing</span>
                </h3>
                <p className="text-[13px] font-poppins text-black/60 mt-1">
                  {ENTERPRISE.description} {ENTERPRISE.bullets.join(' · ')}.
                </p>
              </div>
              <a
                href={ENTERPRISE.href}
                className="inline-flex h-[45px] shrink-0 items-center justify-center rounded-[8px] border border-[#106959] px-6 font-poppins text-sm font-semibold text-[#106959] transition-colors hover:bg-[#106959] hover:text-white"
              >
                {ENTERPRISE.cta}
              </a>
            </div>
            </>
          ) : (
            <p className="text-gray-500 text-sm text-center">No plans available.</p>
          )}
        </div>

        {/* Invoice History */}
        <div className="rounded-2xl border border-slate-200 bg-white overflow-hidden shadow-[0_4px_20px_-4px_rgba(16,105,89,0.1)]">
          <div className="px-6 py-5 border-b border-slate-200">
            <h2 className="text-[20px] font-bold font-poppins text-[#000000]">Invoice History</h2>
            <p className="text-[14px] font-poppins text-black/60 mt-1">Download and view past invoices</p>
          </div>

          {loading ? (
            <div className="p-6 space-y-3">
              {[1, 2, 3].map((i) => (
                <div key={i} className="flex items-center justify-between py-2">
                  <Skeleton className="h-4 w-32" />
                  <Skeleton className="h-4 w-40" />
                  <Skeleton className="h-6 w-16" />
                  <Skeleton className="h-4 w-16" />
                  <Skeleton className="h-4 w-20" />
                </div>
              ))}
            </div>
          ) : invoices.length > 0 ? (
            <table className="w-full">
              <thead className="bg-gray-50 border-b">
                <tr>
                  <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase">
                    Invoice
                  </th>
                  <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase">
                    Period
                  </th>
                  <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase">
                    Status
                  </th>
                  <th className="px-6 py-3 text-right text-xs font-medium text-gray-500 uppercase">
                    Amount
                  </th>
                  <th className="px-6 py-3 text-right text-xs font-medium text-gray-500 uppercase">
                    Actions
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-200">
                {invoices.map((invoice) => (
                  <tr key={invoice.id} className="hover:bg-gray-50">
                    <td className="px-6 py-4 whitespace-nowrap">
                      <div className="text-sm font-medium text-gray-900">
                        {invoice.invoice_number}
                      </div>
                      {invoice.paid_at && (
                        <div className="text-xs text-gray-500">
                          Paid {formatDate(invoice.paid_at)}
                        </div>
                      )}
                    </td>
                    <td className="px-6 py-4 whitespace-nowrap text-sm text-gray-900">
                      {formatDate(invoice.period_start)} — {formatDate(invoice.period_end)}
                    </td>
                    <td className="px-6 py-4 whitespace-nowrap">
                      <span
                        className={`px-2 py-1 text-xs font-semibold rounded ${getStatusColor(
                          invoice.status
                        )}`}
                      >
                        {invoice.status.toUpperCase()}
                      </span>
                    </td>
                    <td className="px-6 py-4 whitespace-nowrap text-right text-sm font-semibold text-gray-900">
                      ${invoice.total.toFixed(2)}
                    </td>
                    <td className="px-6 py-4 whitespace-nowrap text-right">
                      {invoice.invoice_pdf ? (
                        <a
                          href={invoice.invoice_pdf}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="text-blue-600 hover:text-blue-800 text-sm font-medium flex items-center gap-1 ml-auto"
                        >
                          <Download className="w-4 h-4" />
                          Download
                        </a>
                      ) : entitlements?.source === 'polar' ? (
                        <button
                          type="button"
                          onClick={() => billingService.openPortal().catch((err) => toast.error(getErrorMessage(err)))}
                          className="text-blue-600 hover:text-blue-800 text-sm font-medium flex items-center gap-1 ml-auto"
                        >
                          <ExternalLink className="w-4 h-4" />
                          View
                        </button>
                      ) : (
                        <span className="text-gray-400 text-sm">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <div className="px-6 py-12 text-center text-gray-500">
              <p>No invoices yet.</p>
            </div>
          )}
        </div>
      
      {checkoutPlan && (
        <CheckoutModal
          plan={checkoutPlan}
          billingPeriod={billingPeriod}
          returnPath="/dashboard/settings/billing"
          onClose={() => setCheckoutPlan(null)}
          onSuccess={async () => {
            setCheckoutPlan(null);
            await fetchAll();
          }}
        />
      )}
      {topUp && wallet && (
        <TopUpModal
          wallet={wallet}
          activate={topUp.activate}
          returnPath="/dashboard/settings/billing"
          onClose={() => setTopUp(null)}
          onSuccess={async () => {
            setTopUp(null);
            // The plan may have just changed (a first top-up starts Pay As You
            // Go), so re-read everything, not only the balance.
            await Promise.all([fetchAll(), refreshWallet()]);
          }}
        />
      )}
      {addingCard && wallet && (
        <AddCardModal
          wallet={wallet}
          onClose={() => setAddingCard(false)}
          onSaved={async () => {
            setAddingCard(false);
            await Promise.all([refreshWallet(), refreshEntitlements()]);
          }}
        />
      )}
      <ConfirmDialog />
    </div>
  );
}
