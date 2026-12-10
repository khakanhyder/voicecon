'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { toast } from 'sonner'
import { useAuth } from '@/hooks/useAuth'
import { authService } from '@/lib/auth'
import { SocialAuthButtons } from '@/components/auth/SocialAuthButtons'
import { OtpInput } from '@/components/auth/OtpInput'
import { FieldError, errorInputClass, fieldErrorProps } from '@/components/ui/field-error'
import { PasswordInput } from '@/components/ui/password-input'
import { BadgeCheck, Loader2, Mail, Lock, User } from 'lucide-react'
import { PhoneInput } from '@/components/ui/phone-input'
import { DEFAULT_PHONE_COUNTRY, phoneError, phoneToE164, type PhoneValue } from '@/lib/phone'
import { getErrorMessage } from '@/lib/api'
import { personNameError, validatePersonName } from '@/lib/validation'

export default function RegisterPage() {
  const { register, isRegistering } = useAuth()
  const [formData, setFormData] = useState({
    email: '',
    password: '',
    confirmPassword: '',
    full_name: '',
  })
  const [phone, setPhone] = useState<PhoneValue>({ country: DEFAULT_PHONE_COUNTRY, national: '' })
  const [error, setError] = useState('')
  // Newsletters are opt-in: unticked unless the person ticks it.
  const [marketingOptIn, setMarketingOptIn] = useState(false)
  //: Per-field messages, shown under the field they belong to. The form-level
  //: `error` above stays for things that belong to the form as a whole (a
  //: rejected verification code, a server refusal).
  const [errors, setErrors] = useState<{
    full_name?: string
    phone?: string
    password?: string
    confirmPassword?: string
  }>({})

  // ── Email verification ────────────────────────────────────────────────────
  // The account is only created for an address the user has proved they own, so
  // the code step gates the submit button.
  const [codeSent, setCodeSent] = useState(false)
  const [code, setCode] = useState('')
  const [isSendingCode, setIsSendingCode] = useState(false)
  const [isVerifying, setIsVerifying] = useState(false)
  const [verifiedEmail, setVerifiedEmail] = useState<string | null>(null)
  const [verificationToken, setVerificationToken] = useState('')
  const [resendIn, setResendIn] = useState(0)

  const emailIsVerified =
    !!verifiedEmail && verifiedEmail === formData.email.trim().toLowerCase()

  // Countdown for the resend link; the API refuses a resend inside a minute.
  useEffect(() => {
    if (resendIn <= 0) return
    const timer = setTimeout(() => setResendIn((s) => s - 1), 1000)
    return () => clearTimeout(timer)
  }, [resendIn])

  const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const { name, value } = e.target
    setFormData({ ...formData, [name]: value })
    if (error) setError('')
    setErrors((prev) => ({ ...prev, [e.target.name]: undefined }))
    // Editing the address invalidates the code that was sent to the old one.
    if (name === 'email') {
      setCodeSent(false)
      setCode('')
    }
  }

  /** Unlock the email field so a wrong address can be corrected. */
  const clearVerification = () => {
    setVerifiedEmail(null)
    setVerificationToken('')
    setCodeSent(false)
    setCode('')
  }

  const sendCode = async () => {
    const email = formData.email.trim()
    if (!email) {
      setError('Enter your email address first')
      return
    }
    setError('')
    setIsSendingCode(true)
    try {
      const res = await authService.sendEmailCode(email)
      setCodeSent(true)
      setResendIn(60)
      toast.success(res.message)
      if (res.debug_code) {
        // Local dev with no mail server: skip the inbox round-trip.
        setCode(res.debug_code)
        toast.info(`Dev mode — your code is ${res.debug_code}`)
      }
    } catch (err: any) {
      setError(getErrorMessage(err, 'Could not send the verification code'))
    } finally {
      setIsSendingCode(false)
    }
  }

  const submitCode = async (submitted: string) => {
    setError('')
    setIsVerifying(true)
    try {
      const res = await authService.verifyEmailCode(formData.email.trim(), submitted)
      setVerifiedEmail(res.email)
      setVerificationToken(res.email_verification_token)
      setCodeSent(false)
      toast.success('Email verified')
    } catch (err: any) {
      setError(getErrorMessage(err, 'Could not verify that code'))
      setCode('')
    } finally {
      setIsVerifying(false)
    }
  }

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    setError('')
    if (!emailIsVerified) {
      setError('Please verify your email address before creating your account')
      return
    }
    // Every field is checked, and every failure is reported at once under the
    // field it belongs to. The API enforces all of this again — these checks
    // exist to answer immediately, not to be the gate.
    // The same rule the API applies (see validatePersonName): real names only,
    // so "123" or "!!!" stops here rather than becoming the account's name.
    let name = formData.full_name.trim()
    const found: typeof errors = {}

    try {
      name = validatePersonName(formData.full_name)
    } catch (err: any) {
      found.full_name = err.message
    }

    // Optional, but a number that is entered has to be a real one.
    const phoneProblem = phoneError(phone)
    if (phoneProblem) found.phone = phoneProblem

    if (!formData.password) {
      found.password = 'Choose a password'
    } else if (formData.password.length < 8) {
      found.password = 'Password must be at least 8 characters'
    }

    if (!formData.confirmPassword) {
      found.confirmPassword = 'Re-enter your password'
    } else if (formData.password !== formData.confirmPassword) {
      found.confirmPassword = 'Passwords do not match'
    }

    setErrors(found)
    const firstInvalid = (['full_name', 'phone', 'password', 'confirmPassword'] as const).find(
      (field) => found[field],
    )
    if (firstInvalid) {
      document.getElementById(firstInvalid)?.focus()
      return
    }
    register({
      email: formData.email.trim(),
      password: formData.password,
      full_name: name,
      // The person's own number — it goes on their user profile only.
      phone_number: phoneToE164(phone) ?? undefined,
      email_verification_token: verificationToken,
      marketing_opt_in: marketingOptIn,
    })
  }

  const inputClass =
    'w-full rounded-lg border border-slate-300 bg-white px-4 py-2.5 text-sm text-slate-900 outline-none transition-all placeholder:text-slate-400 focus:border-[#243275] focus:ring-3 focus:ring-[#243275]/15 disabled:opacity-50'

  return (
    <div className="w-full max-w-md px-1 lg:max-w-4xl">
      <div className="mb-7">
        <h1 className="text-[28px] font-medium text-slate-900 md:text-3xl md:font-bold">
          Create your account
        </h1>
        <p className="mt-2 text-base text-[#000000]">Get started by choosing a sign-up method.</p>
      </div>

      {/* Social signups */}
      <SocialAuthButtons verb="Sign up" />

      {/* OR divider */}
      <div className="relative my-6">
        <div className="absolute inset-0 flex items-center">
          <div className="w-full border-t border-slate-200" />
        </div>
        <div className="relative flex justify-center">
          <span className="bg-white px-3 text-xs font-medium text-slate-400">OR</span>
        </div>
      </div>

      {error && (
        <div className="mb-5 flex items-start gap-3 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
          <span className="mt-0.5 flex h-5 w-5 flex-shrink-0 items-center justify-center rounded-full bg-red-100 text-xs font-bold text-red-500">
            !
          </span>
          {error}
        </div>
      )}

      {/* noValidate: errors are rendered under each field instead of
          in the browser\'s own bubble — see components/ui/field-error.tsx. */}
      <form onSubmit={handleSubmit} noValidate className="space-y-5">
        {/* Name + Email */}
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
          <div className="space-y-1.5">
            <label htmlFor="full_name" className="block text-base font-semibold text-slate-800">
              Your Name
            </label>
            <div className="relative">
              <User className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
              <input
                id="full_name"
                name="full_name"
                type="text"
                value={formData.full_name}
                onChange={handleChange}
                // Say so as soon as they leave the field, not only at the end.
                onBlur={() => {
                  const problem = formData.full_name.trim() ? personNameError(formData.full_name) : undefined
                  setErrors((prev) => ({ ...prev, full_name: problem }))
                }}
                placeholder="John Doe"
                maxLength={100}
                autoComplete="name"
                required
                disabled={isRegistering}
                {...fieldErrorProps('full_name', errors.full_name)}
                className={`${inputClass} pl-10 ${errors.full_name ? errorInputClass : ''}`}
              />
            </div>
            <FieldError id="full_name-error" message={errors.full_name} />
          </div>
          <div className="space-y-1.5">
            <label htmlFor="email" className="block text-base font-semibold text-slate-800">
              Email address
            </label>
            <div className="flex gap-2">
              <div className="relative flex-1">
                <input
                  id="email"
                  name="email"
                  type="email"
                  value={formData.email}
                  onChange={handleChange}
                  placeholder="info@example.com"
                  required
                  disabled={isRegistering || emailIsVerified}
                  className={`${inputClass} pr-10`}
                />
                {emailIsVerified ? (
                  <BadgeCheck className="pointer-events-none absolute right-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-emerald-600" />
                ) : (
                  <Mail className="pointer-events-none absolute right-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
                )}
              </div>
              {emailIsVerified ? (
                <button
                  type="button"
                  onClick={clearVerification}
                  title="Verified — click to use a different email"
                  className="flex items-center gap-1.5 rounded-lg border border-emerald-200 bg-emerald-50 px-3 text-sm font-semibold text-emerald-700 transition-colors hover:bg-emerald-100"
                >
                  <BadgeCheck className="h-4 w-4" />
                  Verified
                </button>
              ) : (
                <button
                  type="button"
                  onClick={sendCode}
                  disabled={isSendingCode || isRegistering || !formData.email.trim()}
                  className="flex items-center gap-1.5 whitespace-nowrap rounded-lg border border-[#243275] px-4 text-sm font-semibold text-[#243275] transition-all hover:bg-[#243275] hover:text-white disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {isSendingCode && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                  {codeSent ? 'Resend' : 'Verify'}
                </button>
              )}
            </div>
          </div>
        </div>

        {/* Code entry — only while a code is outstanding */}
        {codeSent && !emailIsVerified && (
          <div className="rounded-lg border border-slate-200 bg-slate-50 p-4">
            <p className="text-sm font-semibold text-slate-800">
              Enter the 6-digit code we emailed to {formData.email.trim()}
            </p>
            <p className="mt-0.5 text-xs text-slate-500">
              It expires in 10 minutes. Check your spam folder if it hasn&apos;t arrived.
            </p>
            <div className="mt-3 max-w-xs">
              <OtpInput
                value={code}
                onChange={setCode}
                onComplete={submitCode}
                disabled={isVerifying}
                autoFocus
              />
            </div>
            <div className="mt-3 flex flex-wrap items-center gap-3">
              <button
                type="button"
                onClick={() => submitCode(code)}
                disabled={code.length < 6 || isVerifying}
                className="flex items-center gap-1.5 rounded-lg bg-[#243275] px-4 py-2 text-sm font-semibold text-white transition-all hover:bg-[#1c2960] disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isVerifying && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                Verify email
              </button>
              <button
                type="button"
                onClick={sendCode}
                disabled={resendIn > 0 || isSendingCode}
                className="text-sm font-medium text-slate-500 transition-colors hover:text-slate-700 disabled:cursor-not-allowed disabled:opacity-60"
              >
                {resendIn > 0 ? `Resend in ${resendIn}s` : 'Send a new code'}
              </button>
            </div>
          </div>
        )}

        {/* Phone number */}
        <div className="space-y-1.5">
          <label htmlFor="phone" className="block text-base font-semibold text-slate-800">
            Phone Number <span className="font-normal text-slate-400">(Optional)</span>
          </label>
          <PhoneInput
            id="phone"
            value={phone}
            onChange={(v) => {
              setPhone(v)
              if (errors.phone) setErrors((e) => ({ ...e, phone: undefined }))
            }}
            disabled={isRegistering}
            inputClassName={inputClass}
            error={errors.phone}
          />
          <FieldError id="phone-error" message={errors.phone} />
        </div>

        {/* Password + Confirm */}
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
          <div className="space-y-1.5">
            <label htmlFor="password" className="block text-base font-semibold text-slate-800">
              Password
            </label>
            <PasswordInput
              id="password"
              name="password"
              value={formData.password}
              onChange={handleChange}
              placeholder="Choose a password"
              required
              disabled={isRegistering}
              leftIcon={<Lock className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />}
              {...fieldErrorProps('password', errors.password)}
              className={`${inputClass} pl-10 ${errors.password ? errorInputClass : ''}`}
            />
            <FieldError id="password-error" message={errors.password} />
          </div>
          <div className="space-y-1.5">
            <label
              htmlFor="confirmPassword"
              className="block text-base font-semibold text-slate-800"
            >
              Confirm Password
            </label>
            <PasswordInput
              id="confirmPassword"
              name="confirmPassword"
              value={formData.confirmPassword}
              onChange={handleChange}
              placeholder="Re-enter your password"
              required
              disabled={isRegistering}
              leftIcon={<Lock className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />}
              {...fieldErrorProps('confirmPassword', errors.confirmPassword)}
              className={`${inputClass} pl-10 ${errors.confirmPassword ? errorInputClass : ''}`}
            />
            <FieldError id="confirmPassword-error" message={errors.confirmPassword} />
          </div>
        </div>

        <label className="flex cursor-pointer items-start gap-2.5 text-sm text-slate-700">
          <input
            type="checkbox"
            name="marketing_opt_in"
            checked={marketingOptIn}
            onChange={(e) => setMarketingOptIn(e.target.checked)}
            disabled={isRegistering}
            className="mt-0.5 h-4 w-4 rounded border-slate-300 text-[#243275] focus:ring-[#243275]"
          />
          <span>
            Send me Voicecon news and product updates. You can unsubscribe at any time.
          </span>
        </label>

        {/* Submit */}
        <button
          type="submit"
          disabled={isRegistering || !emailIsVerified}
          title={emailIsVerified ? undefined : 'Verify your email address first'}
          className="shadow-base w-full rounded-lg bg-[#243275] px-4 py-3 text-base font-semibold text-white transition-all hover:bg-[#1c2960] focus:outline-none focus:ring-3 focus:ring-[#243275]/30 disabled:cursor-not-allowed disabled:opacity-60"
        >
          {isRegistering ? (
            <span className="flex items-center justify-center gap-2">
              <span className="h-4 w-4 animate-spin rounded-full border-2 border-white/30 border-t-white" />
              Creating account…
            </span>
          ) : (
            'Sign up Now'
          )}
        </button>
      </form>

      <p className="mt-4 text-xs leading-relaxed text-slate-500">
        By signing up, you agree to our{' '}
        <Link href="/terms" target="_blank" className="font-medium text-brand-600 underline-offset-2 hover:underline">
          Terms of Service
        </Link>{' '}
        and{' '}
        <Link href="/privacy" target="_blank" className="font-medium text-brand-600 underline-offset-2 hover:underline">
          Privacy Policy
        </Link>
        .
      </p>

      <p className="mt-5 text-sm text-[#000000]">
        Already have an account?{' '}
        <Link href="/login" className="font-semibold text-brand-600 hover:text-brand-700">
          Sign in here.
        </Link>
      </p>
    </div>
  )
}
