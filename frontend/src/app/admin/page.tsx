'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import {
  AlertTriangle,
  Bot,
  Building2,
  CheckCircle2,
  CircleDollarSign,
  Clock,
  CreditCard,
  Hash,
  Phone,
  Plug,
  RefreshCw,
  Users,
  Wallet,
  Workflow,
  XCircle,
} from 'lucide-react'
import { adminApi } from '@/lib/admin'
import {
  DEFAULT_PERIOD,
  PERIOD_OPTIONS,
  bucketLabel,
  periodFromSearch,
  periodLabel,
  periodQuery,
  periodToSearch,
  toDayString,
  type Period,
  type PeriodPreset,
} from '@/lib/admin-period'
import {
  AdminButton,
  Callout,
  FilterSelect,
  PageHeader,
  Panel,
  StatCard,
  StatusBadge,
  formatMoney,
  formatNumber,
  inputClass,
} from '@/components/admin/ui'
import { RelativeTime } from '@/components/ui/relative-time'

const BRAND = '#0f7a63'

const SUBSCRIPTION_ORDER = ['active', 'trialing', 'past_due', 'grace', 'expired', 'canceled', 'none']

type Granularity = 'day' | 'month'

function ChartTooltip({ active, payload, label, unit, granularity }: any) {
  if (!active || !payload?.length) return null
  return (
    <div className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs shadow-md">
      <p className="font-medium text-slate-900">{bucketLabel(label, granularity, true)}</p>
      {payload.map((p: any) => (
        <p key={p.dataKey} className="mt-0.5 text-slate-600">
          <span className="font-semibold tabular-nums text-slate-900">{formatNumber(p.value)}</span> {unit}
          {p.payload.minutes != null && unit === 'calls' && (
            <span className="text-slate-500"> · {formatNumber(p.payload.minutes)} min</span>
          )}
        </p>
      ))}
    </div>
  )
}

function PeriodBars({ data, dataKey, unit, granularity }: { data: any[]; dataKey: string; unit: string; granularity: Granularity }) {
  return (
    <div className="h-56">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 8, right: 4, left: -16, bottom: 0 }} barCategoryGap="28%">
          <CartesianGrid vertical={false} stroke="#eef2f6" />
          <XAxis
            dataKey="date"
            tickFormatter={(v) => bucketLabel(v, granularity)}
            tick={{ fontSize: 11, fill: '#64748b' }}
            axisLine={false}
            tickLine={false}
            interval="preserveStartEnd"
            minTickGap={24}
          />
          <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: '#64748b' }} axisLine={false} tickLine={false} />
          <Tooltip cursor={{ fill: 'rgba(15,122,99,0.06)' }} content={<ChartTooltip unit={unit} granularity={granularity} />} />
          <Bar dataKey={dataKey} fill={BRAND} radius={[4, 4, 0, 0]} maxBarSize={28} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}

/** The period picker: presets, plus two date fields for a custom range. */
function PeriodPicker({ period, onChange }: { period: Period; onChange: (p: Period) => void }) {
  const today = toDayString(new Date())
  const choose = (preset: PeriodPreset) => {
    if (preset !== 'custom') return onChange({ preset })
    // Start a custom range from the last 30 days, then let the admin adjust it.
    const from = toDayString(new Date(Date.now() - 29 * 86_400_000))
    onChange({ preset, from: period.from ?? from, to: period.to ?? today })
  }
  return (
    <div className="flex flex-wrap items-center gap-2">
      <FilterSelect label="Period" value={period.preset} onChange={(v) => choose(v as PeriodPreset)} options={PERIOD_OPTIONS} />
      {period.preset === 'custom' && (
        <>
          <div className="w-40">
            <input type="date" aria-label="From date" value={period.from ?? ''} max={period.to || today}
              onChange={(e) => e.target.value && onChange({ ...period, from: e.target.value })}
              className={inputClass} />
          </div>
          <span className="text-sm text-slate-400">to</span>
          <div className="w-40">
            <input type="date" aria-label="To date" value={period.to ?? ''} min={period.from} max={today}
              onChange={(e) => e.target.value && onChange({ ...period, to: e.target.value })}
              className={inputClass} />
          </div>
        </>
      )}
    </div>
  )
}

/** A card that opens a related page. */
function CardLink({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <Link href={href} className="block rounded-xl transition-shadow hover:shadow-md">
      {children}
    </Link>
  )
}

export default function AdminOverviewPage() {
  const { data, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: ['admin', 'overview'],
    queryFn: adminApi.overview,
    refetchInterval: 60_000,
  })

  // The period lives in the address bar, so a refresh or a shared link keeps it.
  const [period, setPeriod] = useState<Period>(DEFAULT_PERIOD)
  useEffect(() => {
    setPeriod(periodFromSearch(window.location.search))
  }, [])
  const changePeriod = (next: Period) => {
    setPeriod(next)
    window.history.replaceState(null, '', `${window.location.pathname}${periodToSearch(next)}`)
  }
  const label = periodLabel(period)

  // Separate query: a failure here leaves the "right now" numbers intact.
  const periodData = useQuery({
    queryKey: ['admin', 'overview-period', period],
    queryFn: () => adminApi.overviewPeriod(periodQuery(period)),
    placeholderData: keepPreviousData,
    refetchInterval: 60_000,
  })
  const p = periodData.data?.kpis
  const money = periodData.data?.revenue?.currencies?.[0]
  const otherCurrencies = (periodData.data?.revenue?.currencies?.length ?? 0) > 1
  const granularity: Granularity = periodData.data?.granularity ?? 'day'
  const per = granularity === 'month' ? 'month' : 'day'
  const periodFailed = Boolean(periodData.error)

  const k = data?.kpis
  // An unused payment provider (Stripe while Polar is active, or the reverse)
  // is allowed to have no keys.
  // Optional all the way down: a partial response (an older backend, a proxy
  // rewriting the body) should degrade to an empty panel, not white-screen the
  // console with "Cannot read properties of undefined".
  const unconfigured = data?.providers?.filter((p) => !p.configured && !p.optional) ?? []
  const subscriptionTotal = Object.values(data?.subscriptions ?? {}).reduce(
    (a, b) => a + b,
    0,
  )

  return (
    <>
      <PageHeader
        title="Overview"
        description="Platform-wide health, growth and anything that needs attention."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <PeriodPicker period={period} onChange={changePeriod} />
            <AdminButton icon={RefreshCw} loading={(isFetching && !isLoading) || (periodData.isFetching && !periodData.isLoading)}
              onClick={() => { refetch(); periodData.refetch() }}>
              Refresh
            </AdminButton>
          </div>
        }
      />

      {error ? (
        <Callout tone="danger" title="Could not load the overview">
          Check that the backend is running.
        </Callout>
      ) : null}

      {unconfigured.length > 0 && (
        <div className="mb-6">
          <Callout tone="warning" title={`${unconfigured.length} provider${unconfigured.length === 1 ? '' : 's'} not configured`}>
            {unconfigured.map((p) => p.label).join(', ')}.{' '}
            <Link href="/admin/api-keys" className="font-medium underline underline-offset-2">
              Add keys
            </Link>
          </Callout>
        </div>
      )}

      {periodFailed && (
        <div className="mb-4">
          <Callout tone="warning" title={`Could not load the numbers for ${label}`}>
            The &ldquo;now&rdquo; numbers below are still current. Try Refresh.
          </Callout>
        </div>
      )}

      <p className="mb-3 text-xs text-slate-500">
        Showing <span className="font-medium text-slate-700">{label}</span>. Cards marked{' '}
        <span className="font-medium text-slate-700">now</span> always show the current state.
      </p>

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <StatCard label="MRR · now" icon={CircleDollarSign} tone="success"
          value={k ? formatMoney(k.mrr) : '—'}
          hint={money
            ? `Excludes PAYG · ${formatMoney(money.subscriptions, money.currency)} paid in this period`
            : 'Stripe/Polar subscriptions · excludes PAYG'} />
        <CardLink href="/admin/organizations">
          <StatCard label="New organizations" icon={Building2}
            value={p ? formatNumber(p.new_organizations) : '—'}
            hint={k ? `${formatNumber(k.organizations_total)} total now · ${k.organizations_suspended} suspended` : undefined} />
        </CardLink>
        <CardLink href="/admin/users">
          <StatCard label="New users" icon={Users}
            value={p ? formatNumber(p.new_users) : '—'}
            hint={k ? `${formatNumber(k.users_total)} total now` : undefined} />
        </CardLink>
        <CardLink href="/admin/calls">
          <StatCard label="Calls" icon={Phone}
            value={p ? formatNumber(p.calls) : '—'}
            hint={p ? `${formatNumber(p.minutes)} minutes` : undefined} />
        </CardLink>

        <StatCard label="Agents created" icon={Bot}
          value={p ? formatNumber(p.agents_created) : '—'}
          hint={k ? `${formatNumber(k.agents_total)} total now` : undefined} />
        <CardLink href="/admin/phone-numbers">
          <StatCard label="Phone numbers added" icon={Hash}
            tone={k && k.phone_numbers_on_hold > 0 ? 'warning' : 'default'}
            value={p ? formatNumber(p.numbers_added) : '—'}
            hint={k
              ? `${formatNumber(k.phone_numbers_active)} active now${k.phone_numbers_on_hold > 0 ? ` · ${k.phone_numbers_on_hold} on hold` : ''}`
              : undefined} />
        </CardLink>
        <CardLink href="/admin/calls?status=failed">
          <StatCard label="Failed calls" icon={XCircle}
            tone={p && p.failed_calls > 0 ? 'warning' : 'default'}
            value={p ? formatNumber(p.failed_calls) : '—'}
            hint={k ? `${k.failed_calls_24h} in the last 24 hours` : undefined} />
        </CardLink>
        <CardLink href="/admin/billing?tab=failures">
          <StatCard label="Payment failures" icon={CreditCard}
            tone={k && k.open_payment_failures > 0 ? 'danger' : 'default'}
            value={p ? formatNumber(p.payment_failures) : '—'}
            hint={k ? `${k.open_payment_failures} still open now` : undefined} />
        </CardLink>

        <CardLink href="/admin/billing?tab=payments">
          <StatCard label="Cash collected" icon={CircleDollarSign} tone="success"
            value={money ? formatMoney(money.cash_collected, money.currency) : '—'}
            hint={money
              ? `${formatMoney(money.subscriptions, money.currency)} subscriptions · ${formatMoney(money.topups, money.currency)} PAYG${money.refunds > 0 ? ` · −${formatMoney(money.refunds, money.currency)} refunds` : ''}`
              : undefined} />
        </CardLink>
        <CardLink href="/admin/billing?tab=wallets">
          <StatCard label="PAYG earned" icon={Phone}
            value={money ? formatMoney(money.payg_spent, money.currency) : '—'}
            hint="Credit customers used on calls and numbers" />
        </CardLink>
        <CardLink href="/admin/billing?tab=wallets">
          <StatCard label="Unused PAYG credit · now" icon={Wallet}
            tone={money && money.negative_balance > 0 ? 'warning' : 'default'}
            value={money ? formatMoney(money.unused_credit, money.currency) : '—'}
            hint={money
              ? money.negative_balance > 0
                ? `${formatMoney(money.negative_balance, money.currency)} owed by wallets below zero`
                : 'Prepaid, not yet used'
              : undefined} />
        </CardLink>
        <CardLink href="/admin/billing?tab=wallets">
          <StatCard label="Paying workspaces" icon={Building2}
            value={periodData.data ? formatNumber(periodData.data.revenue.paying_workspaces) : '—'}
            hint={periodData.data
              ? `${periodData.data.revenue.topup_workspaces} topped up PAYG${otherCurrencies ? ' · other currencies on Billing' : ''}`
              : undefined} />
        </CardLink>
      </div>

      <div className="mt-6 grid gap-6 lg:grid-cols-2">
        <Panel title={`Calls per ${per}`} description={`${label}, all organizations`}>
          {periodData.data
            ? <PeriodBars data={periodData.data.calls_series} dataKey="calls" unit="calls" granularity={granularity} />
            : <div className="h-56 animate-pulse rounded-lg bg-slate-50" />}
        </Panel>
        <Panel title={`New sign-ups per ${per}`} description={label}>
          {periodData.data
            ? <PeriodBars data={periodData.data.signups_series} dataKey="users" unit="users" granularity={granularity} />
            : <div className="h-56 animate-pulse rounded-lg bg-slate-50" />}
        </Panel>
      </div>

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <Panel title="Subscriptions" description="Current status of every organization">
          <ul className="space-y-3">
            {SUBSCRIPTION_ORDER.filter((s) => data?.subscriptions?.[s]).map((s) => {
              const n = data!.subscriptions[s]
              const pct = subscriptionTotal ? Math.round((n / subscriptionTotal) * 100) : 0
              return (
                <li key={s}>
                  <Link href={`/admin/organizations?status=${s}`} className="group block">
                    <div className="flex items-center justify-between text-sm">
                      <StatusBadge status={s} />
                      <span className="tabular-nums text-slate-700 group-hover:text-slate-900">
                        {n} <span className="text-xs text-slate-400">({pct}%)</span>
                      </span>
                    </div>
                    <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-slate-100">
                      <div className="h-full rounded-full bg-slate-400" style={{ width: `${pct}%` }} />
                    </div>
                  </Link>
                </li>
              )
            })}
            {data && subscriptionTotal === 0 && <li className="text-sm text-slate-500">No organizations yet.</li>}
          </ul>
        </Panel>

        <Panel title="Needs attention" description="Issues across all tenants">
          <ul className="divide-y divide-slate-100 text-sm">
            {[
              { label: 'Open payment failures', value: k?.open_payment_failures, href: '/admin/billing?tab=failures', icon: CreditCard },
              { label: 'Broken integration connections', value: k?.broken_connections, href: '/admin/integrations', icon: Plug },
              { label: 'Failed workflow runs (24h)', value: k?.failed_workflow_runs_24h, href: '/admin/integrations?tab=runs', icon: Workflow },
              { label: 'Failed calls (24h)', value: k?.failed_calls_24h, href: '/admin/calls?status=failed', icon: Phone },
            ].map((row) => {
              const Icon = row.icon
              const bad = (row.value ?? 0) > 0
              return (
                <li key={row.label}>
                  <Link href={row.href} className="flex items-center gap-3 py-2.5 hover:text-slate-900">
                    <Icon className="h-4 w-4 text-slate-400" />
                    <span className="flex-1 text-slate-700">{row.label}</span>
                    {bad ? (
                      <span className="flex items-center gap-1 font-semibold tabular-nums text-amber-700">
                        <AlertTriangle className="h-3.5 w-3.5" /> {row.value}
                      </span>
                    ) : (
                      <span className="flex items-center gap-1 text-emerald-700">
                        <CheckCircle2 className="h-3.5 w-3.5" /> {row.value ?? '—'}
                      </span>
                    )}
                  </Link>
                </li>
              )
            })}
          </ul>
        </Panel>

        <Panel title="Providers" description="Platform credentials in effect"
          actions={<Link href="/admin/api-keys" className="text-xs font-medium text-brand-700 hover:underline">Manage</Link>}>
          <ul className="grid grid-cols-1 gap-2 text-sm">
            {data?.providers?.map((p) => (
              <li key={p.id} className="flex items-center justify-between">
                <span className="flex items-center gap-1.5 text-slate-700">
                  {p.label}
                  {p.active_payment_provider && (
                    <span className="rounded bg-brand-50 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-brand-700">Payments</span>
                  )}
                </span>
                {!p.configured && p.optional ? (
                  <span className="text-xs text-slate-400">Not in use</span>
                ) : p.configured ? (
                  <span className="flex items-center gap-1 text-xs font-medium text-emerald-700">
                    <CheckCircle2 className="h-3.5 w-3.5" /> Configured
                  </span>
                ) : (
                  <span className="flex items-center gap-1 text-xs font-medium text-amber-700">
                    <AlertTriangle className="h-3.5 w-3.5" /> Missing
                  </span>
                )}
              </li>
            ))}
          </ul>
        </Panel>
      </div>

      <Panel
        className="mt-6"
        title="Newest organizations"
        actions={<Link href="/admin/organizations" className="text-xs font-medium text-brand-700 hover:underline">View all</Link>}
        bodyClassName="p-0"
      >
        <ul className="divide-y divide-slate-100">
          {data?.recent_organizations?.map((org) => (
            <li key={org.id}>
              <Link href={`/admin/organizations/${org.id}`} className="flex items-center gap-4 px-5 py-3 hover:bg-slate-50">
                <span className="flex h-9 w-9 flex-shrink-0 items-center justify-center rounded-lg bg-slate-100 text-sm font-semibold text-slate-600">
                  {org.name.slice(0, 1).toUpperCase()}
                </span>
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium text-slate-900">
                    {org.name} {!org.is_active && <span className="ml-1 text-xs font-normal text-rose-600">(suspended)</span>}
                  </p>
                  <p className="truncate text-xs text-slate-500">{org.owner.email}</p>
                </div>
                <div className="hidden text-right sm:block">
                  <StatusBadge status={org.subscription?.status} />
                  <p className="mt-1 text-xs text-slate-400">{org.subscription?.plan?.name ?? 'No plan'}</p>
                </div>
                <span className="hidden w-20 text-right text-xs text-slate-400 md:block">
                  <Clock className="mr-1 inline h-3 w-3" />
                  <RelativeTime value={org.created_at} />
                </span>
              </Link>
            </li>
          ))}
          {data && data.recent_organizations.length === 0 && (
            <li className="px-5 py-8 text-center text-sm text-slate-500">No organizations yet.</li>
          )}
        </ul>
      </Panel>
    </>
  )
}
