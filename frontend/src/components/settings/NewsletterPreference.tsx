'use client'

/**
 * The "news and product updates" switch on the profile page.
 *
 * Opt-in: it is off unless the person ticked the box at sign-up or turns it on
 * here. Account, security and billing emails do not depend on it.
 */
import { useState } from 'react'
import { toast } from 'sonner'
import { Mail } from 'lucide-react'

import { getErrorMessage } from '@/lib/api'
import { authService, type User } from '@/lib/auth'

export function NewsletterPreference({
  user,
  onChange,
}: {
  user: User
  onChange: (user: User) => void
}) {
  const [busy, setBusy] = useState(false)
  const subscribed = !!user.marketing_opt_in

  const toggle = async (value: boolean) => {
    setBusy(true)
    try {
      const updated = await authService.updateProfile({ marketing_opt_in: value })
      onChange(updated)
      toast.success(value ? 'You are subscribed to product updates' : 'You are unsubscribed from product updates')
    } catch (err) {
      toast.error(getErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section
      aria-labelledby="newsletter-heading"
      className="flex items-start justify-between gap-4 rounded-2xl border border-slate-200 bg-white p-6"
    >
      <div className="flex items-start gap-3">
        <Mail className="mt-1 h-5 w-5 text-[#0F6A59]" aria-hidden="true" />
        <div>
          <h2 id="newsletter-heading" className="text-xl font-semibold">
            News and product updates
          </h2>
          <p className="mt-1 text-sm text-muted-foreground">
            Occasional emails about new features and tips. Emails about your account, security and
            billing are always sent.
          </p>
        </div>
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={subscribed}
        aria-label="Receive news and product updates"
        disabled={busy}
        onClick={() => toggle(!subscribed)}
        className={`relative mt-1 h-6 w-11 flex-shrink-0 rounded-full transition-colors disabled:opacity-50 ${
          subscribed ? 'bg-[#0F6A59]' : 'bg-slate-300'
        }`}
      >
        <span
          className={`absolute top-0.5 h-5 w-5 rounded-full bg-white shadow transition-all ${
            subscribed ? 'left-[22px]' : 'left-0.5'
          }`}
        />
      </button>
    </section>
  )
}
