'use client'

/**
 * Where a newsletter's "Unsubscribe" link lands. No sign-in: the link carries
 * the user id and a signed token, which can only switch newsletters off.
 * Account, security and billing emails are unaffected.
 */
import { Suspense, useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { useSearchParams } from 'next/navigation'
import { CheckCircle2, MailX } from 'lucide-react'

import { apiClient, getErrorMessage } from '@/lib/api'
import { API_ENDPOINTS } from '@/lib/constants'

type State = 'working' | 'done' | 'failed'

function Unsubscribe() {
  const params = useSearchParams()
  const user = params.get('u') ?? ''
  const token = params.get('t') ?? ''
  const [state, setState] = useState<State>(user && token ? 'working' : 'failed')
  const [message, setMessage] = useState<string | null>(
    user && token ? null : 'This unsubscribe link is incomplete. You can turn newsletters off in Settings.'
  )
  const sent = useRef(false)

  useEffect(() => {
    if (!user || !token || sent.current) return
    sent.current = true
    apiClient
      .post(API_ENDPOINTS.EMAIL_UNSUBSCRIBE, null, { params: { u: user, t: token } })
      .then(() => setState('done'))
      .catch((err) => {
        setMessage(getErrorMessage(err))
        setState('failed')
      })
  }, [user, token])

  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
      <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 text-center shadow-sm">
        {state === 'working' && (
          <p className="text-sm text-slate-600" aria-live="polite">
            Unsubscribing…
          </p>
        )}
        {state === 'done' && (
          <>
            <CheckCircle2 className="mx-auto h-10 w-10 text-[#0F6A59]" aria-hidden="true" />
            <h1 className="mt-4 text-xl font-semibold text-slate-900">You&apos;re unsubscribed</h1>
            <p className="mt-2 text-sm text-slate-600">
              We won&apos;t send you Voicecon news or product updates any more. Emails about your
              account, security and billing still arrive.
            </p>
            <p className="mt-4 text-sm text-slate-600">
              Changed your mind? Turn updates back on in{' '}
              <Link href="/dashboard/settings/profile" className="font-medium text-[#0F6A59] hover:underline">
                Settings
              </Link>
              .
            </p>
          </>
        )}
        {state === 'failed' && (
          <>
            <MailX className="mx-auto h-10 w-10 text-slate-400" aria-hidden="true" />
            <h1 className="mt-4 text-xl font-semibold text-slate-900">We couldn&apos;t unsubscribe you</h1>
            <p className="mt-2 text-sm text-slate-600">{message}</p>
            <p className="mt-4 text-sm text-slate-600">
              <Link href="/dashboard/settings/profile" className="font-medium text-[#0F6A59] hover:underline">
                Manage email preferences
              </Link>
            </p>
          </>
        )}
      </div>
    </main>
  )
}

export default function UnsubscribePage() {
  return (
    <Suspense fallback={null}>
      <Unsubscribe />
    </Suspense>
  )
}
