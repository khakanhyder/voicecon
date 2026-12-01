'use client'

import { useState } from 'react'
import Link from 'next/link'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { CheckCircle2, ExternalLink, RefreshCcw } from 'lucide-react'
import { adminApi } from '@/lib/admin'
import {
  AdminButton,
  Badge,
  Dialog,
  Field,
  FilterSelect,
  PageHeader,
  Pagination,
  Table,
  TableState,
  Td,
  Th,
  Tr,
  errorText,
  formatDate,
  formatMoney,
  humanize,
  SearchInput,
  initialParam,
  inputClass,
} from '@/components/admin/ui'
import type { WalletStatus } from '@/lib/admin'
import { cn } from '@/lib/utils'

const TABS = [
  ['payments', 'Payments'],
  ['wallets', 'PAYG wallets'],
  ['failures', 'Payment failures'],
  ['overage', 'Overage charges'],
  ['events', 'Billing events'],
] as const
type Tab = (typeof TABS)[number][0]

const EVENT_TYPES = [
  'trial_started', 'trial_extended', 'trial_expiring', 'trial_expired', 'trial_converted', 'activated', 'renewed',
  'payment_failed', 'past_due', 'grace_started', 'grace_ended', 'canceled', 'reactivated', 'plan_changed',
]

function PaymentFailures() {
  const qc = useQueryClient()
  const [resolved, setResolved] = useState(false)
  const [page, setPage] = useState(1)
  const [resolving, setResolving] = useState<string | null>(null)
  const [notes, setNotes] = useState('')

  const { data, isLoading, error } = useQuery({
    queryKey: ['admin', 'payment-failures', { resolved, page }],
    queryFn: () => adminApi.paymentFailures({ resolved, page, page_size: 20 }),
    placeholderData: keepPreviousData,
  })

  const resolve = useMutation({
    mutationFn: () => adminApi.resolvePaymentFailure(resolving!, notes || undefined),
    onSuccess: () => {
      toast.success('Marked resolved')
      setResolving(null)
      setNotes('')
      qc.invalidateQueries({ queryKey: ['admin', 'payment-failures'] })
      qc.invalidateQueries({ queryKey: ['admin', 'overview'] })
    },
    onError: (e) => toast.error(errorText(e)),
  })

  return (
    <div className="rounded-xl border border-slate-200 bg-white shadow-sm">
      <div className="flex items-center justify-between gap-3 border-b border-slate-100 p-4">
        <p className="text-sm text-slate-500">Failed card payments reported by Stripe. Stripe keeps retrying on its own schedule.</p>
        <FilterSelect
          label="Resolution"
          value={resolved ? 'resolved' : 'open'}
          onChange={(v) => { setResolved(v === 'resolved'); setPage(1) }}
          options={[{ value: 'open', label: 'Open' }, { value: 'resolved', label: 'Resolved' }]}
        />
      </div>
      <Table>
        <thead>
          <tr><Th>When</Th><Th>Organization</Th><Th>Amount</Th><Th>Reason</Th><Th>Customer notified</Th><Th /></tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          <TableState colSpan={6} loading={isLoading} error={error} empty={data?.items.length === 0}
            emptyText={resolved ? 'No resolved failures.' : 'No open payment failures.'} />
          {data?.items.map((f) => (
            <Tr key={f.id}>
              <Td className="text-slate-500">{formatDate(f.created_at, true)}</Td>
              <Td><Link href={`/admin/organizations/${f.organization_id}`} className="font-medium text-slate-900 hover:underline">{f.organization_name}</Link></Td>
              <Td className="tabular-nums">{formatMoney(f.amount_due, f.currency ?? 'usd')}</Td>
              <Td className="max-w-xs whitespace-normal text-xs text-slate-600">
                {f.failure_message}
                {f.failure_code && <span className="ml-1 font-mono text-slate-400">({f.failure_code})</span>}
                {f.resolution_notes && <p className="mt-1 text-emerald-700">Note: {f.resolution_notes}</p>}
              </Td>
              <Td>{f.customer_notified ? <Badge tone="success">Yes</Badge> : <Badge>No</Badge>}</Td>
              <Td className="text-right">
                <div className="flex justify-end gap-2">
                  {f.hosted_invoice_url && (
                    <a href={f.hosted_invoice_url} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-1 text-xs font-medium text-brand-700 hover:underline">
                      Invoice <ExternalLink className="h-3 w-3" />
                    </a>
                  )}
                  {!f.resolved && (
                    <AdminButton icon={CheckCircle2} onClick={() => setResolving(f.id)}>Resolve</AdminButton>
                  )}
                </div>
              </Td>
            </Tr>
          ))}
        </tbody>
      </Table>
      {data && data.total > 0 && <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} />}

      <Dialog
        open={!!resolving}
        onClose={() => setResolving(null)}
        title="Mark payment failure resolved"
        description="This only records that it was handled. It does not retry the charge or change the subscription."
        footer={
          <>
            <AdminButton variant="ghost" onClick={() => setResolving(null)}>Cancel</AdminButton>
            <AdminButton variant="primary" loading={resolve.isPending} onClick={() => resolve.mutate()}>Mark resolved</AdminButton>
          </>
        }
      >
        <Field label="Notes">
          <textarea rows={3} value={notes} onChange={(e) => setNotes(e.target.value)} className={`${inputClass} h-auto py-2`} placeholder="e.g. Customer updated their card; Stripe retry succeeded." />
        </Field>
      </Dialog>
    </div>
  )
}

const OVERAGE_TONE = { billed: 'success', pending: undefined, failed: 'warning', unbillable: 'danger' } as const

function OverageCharges() {
  const qc = useQueryClient()
  const [status, setStatus] = useState('')
  const [page, setPage] = useState(1)
  const { data, isLoading, error } = useQuery({
    queryKey: ['admin', 'overage', { status, page }],
    queryFn: () => adminApi.overageCharges({ status, page, page_size: 25 }),
    placeholderData: keepPreviousData,
  })
  const retry = useMutation({
    mutationFn: (id: string) => adminApi.retryOverageCharge(id),
    onSuccess: (r) => {
      toast[r.status === 'billed' ? 'success' : 'error'](r.status === 'billed' ? 'Charge sent' : `Still ${r.status}`)
      qc.invalidateQueries({ queryKey: ['admin', 'overage'] })
    },
    onError: (e) => toast.error(errorText(e)),
  })
  return (
    <div className="rounded-xl border border-slate-200 bg-white shadow-sm">
      <div className="flex items-center justify-between gap-3 border-b border-slate-100 p-4">
        <p className="text-sm text-slate-500">
          Minutes past a subscription&apos;s allowance, and whether they reached the customer&apos;s next Stripe or Polar invoice. Failed pushes are retried every 15 minutes.
        </p>
        <FilterSelect
          label="Status"
          value={status}
          onChange={(v) => { setStatus(v); setPage(1) }}
          options={[
            { value: '', label: 'All' },
            { value: 'billed', label: 'Billed' },
            { value: 'pending', label: 'Pending' },
            { value: 'failed', label: 'Failed' },
            { value: 'unbillable', label: 'Needs attention' },
          ]}
        />
      </div>
      <Table>
        <thead>
          <tr><Th>When</Th><Th>Organization</Th><Th>Provider</Th><Th>Minutes</Th><Th>Amount</Th><Th>Status</Th><Th /></tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          <TableState colSpan={7} loading={isLoading} error={error} empty={data?.items.length === 0} emptyText="No overage charges." />
          {data?.items.map((o) => (
            <Tr key={o.id}>
              <Td className="text-slate-500">{formatDate(o.created_at, true)}</Td>
              <Td><Link href={`/admin/organizations/${o.organization_id}`} className="font-medium text-slate-900 hover:underline">{o.organization_name}</Link></Td>
              <Td>{humanize(o.provider)}</Td>
              <Td className="tabular-nums">{o.minutes ?? '—'}{o.rate != null && <span className="ml-1 text-xs text-slate-400">@ {formatMoney(o.rate)}</span>}</Td>
              <Td className="tabular-nums">{formatMoney(o.amount)}</Td>
              <Td className="max-w-xs whitespace-normal">
                <Badge tone={OVERAGE_TONE[o.status]}>{o.status === 'unbillable' ? 'Needs attention' : humanize(o.status)}</Badge>
                {o.reason && <p className="mt-1 text-xs text-slate-500">{o.reason}</p>}
                {o.reference && <p className="mt-1 font-mono text-xs text-slate-400">{o.reference}</p>}
              </Td>
              <Td className="text-right">
                {o.status !== 'billed' && (
                  <AdminButton icon={RefreshCcw} loading={retry.isPending && retry.variables === o.id} onClick={() => retry.mutate(o.id)}>
                    Retry
                  </AdminButton>
                )}
              </Td>
            </Tr>
          ))}
        </tbody>
      </Table>
      {data && data.total > 0 && <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} />}
    </div>
  )
}

function EventLedger() {
  const [eventType, setEventType] = useState('')
  const [page, setPage] = useState(1)
  const { data, isLoading, error } = useQuery({
    queryKey: ['admin', 'billing-events', { eventType, page }],
    queryFn: () => adminApi.billingEvents({ event_type: eventType, page, page_size: 25 }),
    placeholderData: keepPreviousData,
  })
  return (
    <div className="rounded-xl border border-slate-200 bg-white shadow-sm">
      <div className="flex items-center justify-between gap-3 border-b border-slate-100 p-4">
        <p className="text-sm text-slate-500">Every subscription change across all organizations, newest first.</p>
        <FilterSelect
          label="Event type"
          value={eventType}
          onChange={(v) => { setEventType(v); setPage(1) }}
          options={[{ value: '', label: 'All events' }, ...EVENT_TYPES.map((t) => ({ value: t, label: humanize(t) }))]}
        />
      </div>
      <Table>
        <thead><tr><Th>When</Th><Th>Organization</Th><Th>Event</Th><Th>Status change</Th><Th>By</Th></tr></thead>
        <tbody className="divide-y divide-slate-100">
          <TableState colSpan={5} loading={isLoading} error={error} empty={data?.items.length === 0} emptyText="No billing events." />
          {data?.items.map((e) => (
            <Tr key={e.id}>
              <Td className="text-slate-500">{formatDate(e.created_at, true)}</Td>
              <Td><Link href={`/admin/organizations/${e.organization_id}`} className="font-medium text-slate-900 hover:underline">{e.organization_name}</Link></Td>
              <Td>{humanize(e.event_type)}</Td>
              <Td className="text-xs text-slate-500">{e.from_status || e.to_status ? `${e.from_status ?? '—'} → ${e.to_status ?? '—'}` : '—'}</Td>
              <Td><Badge tone={e.actor_type === 'admin' ? 'brand' : 'neutral'}>{humanize(e.actor_type)}</Badge></Td>
            </Tr>
          ))}
        </tbody>
      </Table>
      {data && data.total > 0 && <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} />}
    </div>
  )
}

const KIND_LABEL: Record<string, string> = {
  subscription: 'Subscription',
  topup: 'PAYG top-up',
  refund: 'Refund',
  adjustment: 'Manual credit',
}
const KIND_TONE = { subscription: 'brand', topup: 'success', refund: 'danger', adjustment: 'neutral' } as const

function Payments() {
  const [kind, setKind] = useState(() => initialParam('kind'))
  const [provider, setProvider] = useState('')
  const [q, setQ] = useState('')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [page, setPage] = useState(1)
  const { data, isLoading, error } = useQuery({
    queryKey: ['admin', 'payments', { kind, provider, q, dateFrom, dateTo, page }],
    queryFn: () => adminApi.payments({ kind, provider, q, date_from: dateFrom, date_to: dateTo, page, page_size: 25 }),
    placeholderData: keepPreviousData,
  })
  const reset = (fn: () => void) => { fn(); setPage(1) }

  return (
    <div className="space-y-4">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {(data?.totals?.length ? data.totals : [{ currency: 'usd', collected: 0, refunded: 0, net: 0, payments: 0, adjustments: 0 }]).map((t) => (
          <div key={t.currency} className="contents">
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
              <p className="text-xs font-medium uppercase tracking-wide text-slate-500">Collected{data && data.totals.length > 1 ? ` · ${t.currency.toUpperCase()}` : ''}</p>
              <p className="mt-2 text-2xl font-semibold tabular-nums text-slate-900">{formatMoney(t.collected, t.currency)}</p>
              <p className="mt-1 text-xs text-slate-500">{t.payments} payment{t.payments === 1 ? '' : 's'} in this view</p>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
              <p className="text-xs font-medium uppercase tracking-wide text-slate-500">Refunded</p>
              <p className="mt-2 text-2xl font-semibold tabular-nums text-slate-900">{formatMoney(t.refunded, t.currency)}</p>
              <p className="mt-1 text-xs text-slate-500">PAYG top-ups given back</p>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
              <p className="text-xs font-medium uppercase tracking-wide text-slate-500">Net</p>
              <p className="mt-2 text-2xl font-semibold tabular-nums text-emerald-700">{formatMoney(t.net, t.currency)}</p>
              <p className="mt-1 text-xs text-slate-500">Collected minus refunds</p>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
              <p className="text-xs font-medium uppercase tracking-wide text-slate-500">Manual credit</p>
              <p className="mt-2 text-2xl font-semibold tabular-nums text-slate-900">{formatMoney(t.adjustments, t.currency)}</p>
              <p className="mt-1 text-xs text-slate-500">Given by staff, not cash</p>
            </div>
          </div>
        ))}
      </div>

      <div className="rounded-xl border border-slate-200 bg-white shadow-sm">
        <div className="flex flex-wrap items-center gap-3 border-b border-slate-100 p-4">
          <SearchInput value={q} onChange={(v) => reset(() => setQ(v))} placeholder="Workspace, owner email or reference" className="w-full sm:w-72" />
          <FilterSelect
            label="Type"
            value={kind}
            onChange={(v) => reset(() => setKind(v))}
            options={[
              { value: '', label: 'All types' },
              { value: 'subscription', label: 'Subscriptions' },
              { value: 'topup', label: 'PAYG top-ups' },
              { value: 'refund', label: 'Refunds' },
              { value: 'adjustment', label: 'Manual credit' },
            ]}
          />
          <FilterSelect
            label="Provider"
            value={provider}
            onChange={(v) => reset(() => setProvider(v))}
            options={[
              { value: '', label: 'All providers' },
              { value: 'stripe', label: 'Stripe' },
              { value: 'polar', label: 'Polar' },
              { value: 'admin', label: 'Admin' },
            ]}
          />
          <label className="flex items-center gap-2 text-sm text-slate-500">
            From
            <input type="date" aria-label="From date" value={dateFrom} max={dateTo || undefined}
              onChange={(e) => reset(() => setDateFrom(e.target.value))} className={`${inputClass} w-auto`} />
          </label>
          <label className="flex items-center gap-2 text-sm text-slate-500">
            To
            <input type="date" aria-label="To date" value={dateTo} min={dateFrom || undefined}
              onChange={(e) => reset(() => setDateTo(e.target.value))} className={`${inputClass} w-auto`} />
          </label>
        </div>
        <Table>
          <thead>
            <tr><Th>When</Th><Th>Workspace</Th><Th>Type</Th><Th>Provider</Th><Th>Reference</Th><Th className="text-right">Amount</Th></tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            <TableState colSpan={6} loading={isLoading} error={error} empty={data?.items.length === 0} emptyText="No payments match." />
            {data?.items.map((p) => (
              <Tr key={`${p.kind}:${p.id}`}>
                <Td className="text-slate-500">{formatDate(p.at, true)}</Td>
                <Td>
                  <Link href={`/admin/organizations/${p.organization_id}`} className="font-medium text-slate-900 hover:underline">{p.organization_name}</Link>
                  {p.owner_email && <p className="text-xs text-slate-500">{p.owner_email}</p>}
                </Td>
                <Td>
                  <Badge tone={KIND_TONE[p.kind]}>{KIND_LABEL[p.kind] ?? humanize(p.kind)}</Badge>
                  {p.kind === 'subscription' && p.status !== 'paid' && (
                    <p className="mt-1 text-xs text-amber-700">{humanize(p.status)} · not counted</p>
                  )}
                </Td>
                <Td>{humanize(p.provider)}</Td>
                <Td className="max-w-[16rem]">
                  {p.link ? (
                    <a href={p.link} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 font-mono text-xs text-brand-700 hover:underline">
                      {p.reference ?? 'Invoice'} <ExternalLink className="h-3 w-3" />
                    </a>
                  ) : (
                    <span className="block truncate font-mono text-xs text-slate-500" title={p.reference ?? undefined}>{p.reference ?? '—'}</span>
                  )}
                  {p.description && <p className="truncate text-xs text-slate-400">{p.description}</p>}
                </Td>
                <Td className={cn('text-right tabular-nums font-medium', p.amount < 0 ? 'text-rose-700' : p.counted ? 'text-emerald-700' : 'text-slate-500')}>
                  {p.amount > 0 ? '+' : ''}{formatMoney(p.amount, p.currency)}
                </Td>
              </Tr>
            ))}
          </tbody>
        </Table>
        {data && data.total > 0 && <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} />}
      </div>
    </div>
  )
}

const WALLET_STATUS: Record<WalletStatus, { label: string; tone: 'neutral' | 'success' | 'warning' | 'danger' | 'info'; hint: string }> = {
  active: { label: 'Active', tone: 'success', hint: 'Has credit and is using it' },
  low: { label: 'Low balance', tone: 'warning', hint: 'Under the plan’s low-balance line' },
  empty: { label: 'Empty', tone: 'danger', hint: 'At or below zero, calls are blocked' },
  dormant: { label: 'Dormant', tone: 'info', hint: 'Has credit, no top-up or spend in 30 days' },
  never_paid: { label: 'Never paid', tone: 'neutral', hint: 'No top-up yet' },
}
const WALLET_ORDER: WalletStatus[] = ['active', 'low', 'empty', 'dormant', 'never_paid']

function Wallets() {
  const [status, setStatus] = useState('')
  const [q, setQ] = useState('')
  const [page, setPage] = useState(1)
  const { data, isLoading, error } = useQuery({
    queryKey: ['admin', 'wallets', { status, q, page }],
    queryFn: () => adminApi.wallets({ status, q, page, page_size: 25 }),
    placeholderData: keepPreviousData,
  })
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        {WALLET_ORDER.map((s) => (
          <button
            key={s}
            type="button"
            onClick={() => { setStatus(status === s ? '' : s); setPage(1) }}
            className={cn(
              'rounded-xl border bg-white p-4 text-left shadow-sm transition-colors',
              status === s ? 'border-slate-900 ring-1 ring-slate-900' : 'border-slate-200 hover:border-slate-300',
            )}
          >
            <Badge tone={WALLET_STATUS[s].tone} dot>{WALLET_STATUS[s].label}</Badge>
            <p className="mt-2 text-2xl font-semibold tabular-nums text-slate-900">{data?.counts?.[s] ?? '—'}</p>
            <p className="mt-1 text-xs text-slate-500">{WALLET_STATUS[s].hint}</p>
          </button>
        ))}
      </div>

      <div className="rounded-xl border border-slate-200 bg-white shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 p-4">
          <p className="text-sm text-slate-500">Every workspace on Pay As You Go, or holding prepaid credit. Click a card above to filter.</p>
          <SearchInput value={q} onChange={(v) => { setQ(v); setPage(1) }} placeholder="Workspace or owner email" className="w-full sm:w-72" />
        </div>
        <Table>
          <thead>
            <tr>
              <Th>Workspace</Th><Th>Status</Th><Th className="text-right">Balance</Th><Th className="text-right">Total paid</Th>
              <Th className="text-right">Spent (30d)</Th><Th>Last top-up</Th><Th>Last spend</Th><Th>Auto-recharge</Th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            <TableState colSpan={8} loading={isLoading} error={error} empty={data?.items.length === 0} emptyText="No Pay As You Go workspaces match." />
            {data?.items.map((w) => (
              <Tr key={w.organization_id}>
                <Td>
                  <Link href={`/admin/organizations/${w.organization_id}`} className="font-medium text-slate-900 hover:underline">{w.organization_name}</Link>
                  {w.owner_email && <p className="text-xs text-slate-500">{w.owner_email}</p>}
                  {(!w.on_payg || !w.organization_active) && (
                    <p className="text-xs text-amber-700">
                      {!w.organization_active ? 'Workspace suspended' : `Now on ${w.plan_name ?? 'another plan'}`}
                    </p>
                  )}
                </Td>
                <Td><Badge tone={WALLET_STATUS[w.status].tone} dot>{WALLET_STATUS[w.status].label}</Badge></Td>
                <Td className={cn('text-right tabular-nums font-medium', w.balance <= 0 ? 'text-rose-700' : 'text-slate-900')}>{formatMoney(w.balance, w.currency)}</Td>
                <Td className="text-right tabular-nums">
                  {formatMoney(w.total_topped_up, w.currency)}
                  <p className="text-xs text-slate-400">
                    {w.topups} top-up{w.topups === 1 ? '' : 's'}{w.total_refunded > 0 ? ` · ${formatMoney(w.total_refunded, w.currency)} refunded` : ''}
                  </p>
                </Td>
                <Td className="text-right tabular-nums">{formatMoney(w.spent_30d, w.currency)}</Td>
                <Td className="text-slate-500">{w.last_topup_at ? formatDate(w.last_topup_at, true) : 'Never'}</Td>
                <Td className="text-slate-500">{w.last_spend_at ? formatDate(w.last_spend_at, true) : '—'}</Td>
                <Td>{w.auto_recharge ? <Badge tone="success">On</Badge> : <span className="text-slate-400">Off</span>}</Td>
              </Tr>
            ))}
          </tbody>
        </Table>
        {data && data.total > 0 && <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} />}
      </div>
    </div>
  )
}

export default function BillingPage() {
  const qc = useQueryClient()
  const [tab, setTab] = useState<Tab>(() => {
    const requested = initialParam('tab') as Tab
    return TABS.some(([key]) => key === requested) ? requested : 'payments'
  })
  const reconcile = useMutation({
    mutationFn: adminApi.reconcile,
    onSuccess: (r) => {
      toast.success(r.changed ? `Reconciler applied ${r.changed} change(s)` : 'Reconciler ran — nothing to change', { description: r.report })
      qc.invalidateQueries({ queryKey: ['admin'] })
    },
    onError: (e) => toast.error(errorText(e)),
  })

  return (
    <>
      <PageHeader
        title="Billing"
        description="Who paid and how much, Pay As You Go wallets, payment failures and the subscription ledger. Use an organization's page to extend trials, grant plans or set overrides."
        actions={
          <AdminButton icon={RefreshCcw} loading={reconcile.isPending} onClick={() => reconcile.mutate()}>
            Run reconciler now
          </AdminButton>
        }
      />
      <div className="mb-4 inline-flex flex-wrap rounded-lg border border-slate-200 bg-white p-1 shadow-sm">
        {TABS.map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => setTab(key)}
            className={cn('rounded-md px-3 py-1.5 text-sm font-medium transition-colors', tab === key ? 'bg-slate-900 text-white' : 'text-slate-600 hover:bg-slate-50')}
          >
            {label}
          </button>
        ))}
      </div>
      {tab === 'payments' ? <Payments />
        : tab === 'wallets' ? <Wallets />
        : tab === 'failures' ? <PaymentFailures />
        : tab === 'overage' ? <OverageCharges />
        : <EventLedger />}
    </>
  )
}
