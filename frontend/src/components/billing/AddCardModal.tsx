'use client'

/**
 * Save a card for automatic charges. Nothing is charged now.
 *
 * On a free trial this is what lets calls start: the free credit is used
 * first, and once it runs low the card is charged (at least the platform's
 * smallest automatic charge, $5) and the workspace moves to Pay As You Go.
 * Elsewhere it replaces the card auto-recharge uses.
 *
 * The card goes straight to Stripe (a SetupIntent); the bank may ask the
 * cardholder to approve it once, so later charges can go through while they
 * are away. The server re-reads the result from Stripe before saving anything.
 */
import { useEffect, useMemo, useState } from 'react'
import { CardElement, Elements, useElements, useStripe } from '@stripe/react-stripe-js'
import { toast } from 'sonner'
import { CreditCard, Lock } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { ModalOverlay } from '@/components/ui/modal-overlay'
import { getErrorMessage } from '@/lib/api'
import { perMinute } from '@/lib/pricing'
import { getStripe, isStripeConfigured } from '@/lib/stripe'
import { autoChargeProblem, formatMoney, walletService, type Wallet } from '@/lib/wallet'
import { cn } from '@/lib/utils'
import { BillingOwnerNotice, useBillingAccess } from './BillingOwnerNotice'

interface Props {
  wallet: Wallet
  onClose: () => void
  /** The card is saved; refresh whatever shows the wallet and entitlements. */
  onSaved: (wallet: Wallet) => void
}

/** Amounts offered for the automatic charge: the minimum, then a few presets above it. */
function chargeOptions(wallet: Wallet): number[] {
  const minimum = wallet.auto_charge_minimum || 5
  const above = wallet.topup.presets.filter((p) => p > minimum).slice(0, 3)
  return [minimum, ...above]
}

function CardForm({
  wallet,
  busy,
  setBusy,
  onSaved,
}: {
  wallet: Wallet
  busy: boolean
  setBusy: (v: boolean) => void
  onSaved: (wallet: Wallet) => void
}) {
  const stripe = useStripe()
  const elements = useElements()
  const options = chargeOptions(wallet)
  const [charge, setCharge] = useState<number>(
    wallet.auto_recharge.amount && wallet.auto_recharge.amount >= options[0]
      ? wallet.auto_recharge.amount
      : options[0]
  )
  const [error, setError] = useState<string | null>(null)

  const save = async () => {
    const problem = autoChargeProblem(charge, wallet)
    if (problem) return setError(problem)
    if (!stripe || !elements) {
      toast.error('The card form is still loading')
      return
    }
    const card = elements.getElement(CardElement)
    if (!card) return
    setBusy(true)
    setError(null)
    try {
      const saved = await walletService.saveCard(stripe, card, { auto_charge_amount: charge })
      onSaved(saved)
    } catch (err) {
      setError(getErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const chip = (active: boolean) =>
    cn(
      'rounded-lg border px-2 py-2 text-sm font-semibold transition-colors',
      active
        ? 'border-[#106959] bg-[#106959]/10 text-[#106959]'
        : 'border-gray-300 text-gray-700 hover:border-[#106959]'
    )

  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-gray-300 p-3">
        <CardElement options={{ style: { base: { fontSize: '15px' } } }} />
      </div>

      <fieldset disabled={busy}>
        <legend className="mb-2 text-sm font-medium text-gray-700">
          When credit runs low, charge this card
        </legend>
        <div className="grid grid-cols-4 gap-2">
          {options.map((value) => (
            <button
              key={value}
              type="button"
              aria-pressed={charge === value}
              onClick={() => setCharge(value)}
              className={chip(charge === value)}
            >
              {formatMoney(value).replace('.00', '')}
            </button>
          ))}
        </div>
        <p className="mt-2 text-xs text-gray-500">
          The smallest automatic charge is {formatMoney(options[0])}. You can change it or switch it
          off later under Billing.
        </p>
      </fieldset>

      {error && (
        <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">
          {error}
        </p>
      )}

      <Button className="w-full bg-[#106959] text-white hover:bg-[#0c5044]" onClick={save} disabled={busy}>
        {busy ? 'Saving…' : 'Save card'}
      </Button>
      <p className="flex items-center justify-center gap-1.5 text-xs text-gray-500">
        <Lock className="h-3 w-3" aria-hidden="true" />
        Nothing is charged now. Card details go straight to Stripe; your bank may ask you to approve the card.
      </p>
    </div>
  )
}

export function AddCardModal({ wallet, onClose, onSaved }: Props) {
  const { canManage } = useBillingAccess()
  const [busy, setBusy] = useState(false)
  const stripePromise = useMemo(() => getStripe(wallet.publishable_key), [wallet.publishable_key])
  const [stripeFailed, setStripeFailed] = useState(false)
  useEffect(() => {
    let active = true
    stripePromise
      .then((stripe) => active && !stripe && setStripeFailed(true))
      .catch(() => active && setStripeFailed(true))
    return () => {
      active = false
    }
  }, [stripePromise])

  const available =
    wallet.checkout_mode === 'card' &&
    wallet.auto_recharge.supported &&
    isStripeConfigured(wallet.publishable_key)

  const saved = (next: Wallet) => {
    toast.success(
      wallet.trial ? 'Card saved. Your agents can make and take calls now.' : 'Card saved.'
    )
    onSaved(next)
  }

  return (
    // No backdrop close: a stray click outside would throw away a typed card.
    <ModalOverlay onClose={onClose} busy={busy} closeOnBackdrop={false} className="bg-black/40">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="add-card-title"
        className="w-full max-w-md rounded-xl bg-white p-6 shadow-xl"
      >
        <div className="space-y-4">
          <div>
            <h3 id="add-card-title" className="flex items-center gap-2 text-lg font-bold text-gray-900">
              <CreditCard className="h-5 w-5 text-[#106959]" aria-hidden="true" />
              {wallet.trial ? 'Add a card to start calling' : 'Add a card'}
            </h3>
            <p className="mt-1 text-sm text-gray-600">
              {wallet.trial
                ? `Your free trial includes ${formatMoney(wallet.free_credit || wallet.balance)} of call credit, used first at ${perMinute(wallet.per_minute)} a minute. When it runs low we charge this card and you move to Pay As You Go. No monthly fee.`
                : 'We charge this card automatically when your balance runs low, so calls never stop.'}
            </p>
          </div>

          {!canManage ? (
            <BillingOwnerNotice />
          ) : !available ? (
            <p className="rounded-lg border border-yellow-200 bg-yellow-50 p-3 text-sm text-yellow-800">
              Cards can&apos;t be saved right now. Please try again later.
            </p>
          ) : stripeFailed ? (
            <p className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">
              The secure card form couldn&apos;t load. Check your connection or disable any content
              blocker for this site, then reload the page and try again.
            </p>
          ) : (
            <Elements key={wallet.publishable_key ?? ''} stripe={stripePromise}>
              <CardForm wallet={wallet} busy={busy} setBusy={setBusy} onSaved={saved} />
            </Elements>
          )}

          <div className="flex justify-end">
            <Button variant="ghost" onClick={onClose} disabled={busy}>
              {canManage ? 'Cancel' : 'Close'}
            </Button>
          </div>
        </div>
      </div>
    </ModalOverlay>
  )
}
