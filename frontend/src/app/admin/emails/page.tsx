'use client'

import { useState } from 'react'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { Download, Eye, Send } from 'lucide-react'
import { adminApi, type EmailCampaign, type EmailCampaignStatus, type EmailMessageBody } from '@/lib/admin'
import {
  AdminButton,
  Badge,
  Callout,
  Dialog,
  FilterSelect,
  PageHeader,
  Pagination,
  Panel,
  SearchInput,
  Table,
  TableState,
  Td,
  Th,
  Tr,
  errorText,
  formatDate,
  type Tone,
} from '@/components/admin/ui'
import { EmailMessageFields, EmailPreviewButton, messageProblem } from '@/components/admin/EmailMessageFields'

const EMPTY: EmailMessageBody = { subject: '', preview: '', body: '' }

const STATUS: Record<EmailCampaignStatus, [Tone, string]> = {
  sending: ['info', 'Sending'],
  sent: ['success', 'Sent'],
  partial: ['warning', 'Partly sent'],
  failed: ['danger', 'Failed'],
}

function CampaignStatus({ c }: { c: EmailCampaign }) {
  const [tone, label] = STATUS[c.status] ?? ['neutral', c.status]
  return (
    <Badge tone={tone} dot>
      {label}
    </Badge>
  )
}

function Composer({ subscribers }: { subscribers: number | undefined }) {
  const qc = useQueryClient()
  const [message, setMessage] = useState<EmailMessageBody>(EMPTY)
  const [confirming, setConfirming] = useState(false)
  const problem = messageProblem(message)

  const test = useMutation({
    mutationFn: () => adminApi.sendNewsletter({ ...message, test: true }),
    onSuccess: (r) => toast.success(`Test sent to ${'sent_to' in r ? r.sent_to : 'you'}`),
    onError: (e) => toast.error(errorText(e)),
  })
  const send = useMutation({
    mutationFn: () => adminApi.sendNewsletter(message),
    onSuccess: () => {
      toast.success('Newsletter is on its way')
      setConfirming(false)
      setMessage(EMPTY)
      qc.invalidateQueries({ queryKey: ['admin', 'email-campaigns'] })
    },
    onError: (e) => toast.error(errorText(e)),
  })

  const busy = test.isPending || send.isPending
  return (
    <Panel
      title="Write a newsletter"
      description="Goes only to people who opted in. Every email carries a one-click unsubscribe link."
    >
      <EmailMessageFields value={message} onChange={setMessage} disabled={busy} rows={12} />
      <div className="mt-4 flex flex-wrap items-center justify-end gap-2">
        {problem && (message.subject || message.body) && <span className="mr-auto text-xs text-slate-500">{problem}</span>}
        <EmailPreviewButton message={message} kind="newsletter" disabled={!!problem || busy} />
        <AdminButton icon={Eye} loading={test.isPending} disabled={!!problem || busy} onClick={() => test.mutate()}>
          Send me a test
        </AdminButton>
        <AdminButton
          variant="primary"
          icon={Send}
          disabled={!!problem || busy || !subscribers}
          onClick={() => setConfirming(true)}
        >
          Send to {subscribers?.toLocaleString() ?? '…'} subscriber{subscribers === 1 ? '' : 's'}
        </AdminButton>
      </div>

      <Dialog
        open={confirming}
        onClose={() => !send.isPending && setConfirming(false)}
        title="Send this newsletter?"
        description={
          <>
            <strong>{message.subject}</strong> will go to {subscribers?.toLocaleString()} subscriber
            {subscribers === 1 ? '' : 's'}. Emails that have gone out can&apos;t be recalled.
          </>
        }
        footer={
          <>
            <AdminButton variant="ghost" disabled={send.isPending} onClick={() => setConfirming(false)}>
              Cancel
            </AdminButton>
            <AdminButton variant="primary" icon={Send} loading={send.isPending} onClick={() => send.mutate()}>
              Send now
            </AdminButton>
          </>
        }
      />
    </Panel>
  )
}

function Subscribers() {
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(1)
  const [exporting, setExporting] = useState(false)
  const { data, isLoading, error } = useQuery({
    queryKey: ['admin', 'subscribers', search, page],
    queryFn: () => adminApi.subscribers({ search: search || undefined, page }),
    placeholderData: keepPreviousData,
  })

  const exportCsv = async () => {
    setExporting(true)
    try {
      const blob = await adminApi.exportSubscribers()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = 'newsletter-subscribers.csv'
      a.click()
      URL.revokeObjectURL(url)
    } catch (e) {
      toast.error(errorText(e))
    } finally {
      setExporting(false)
    }
  }

  return (
    <Panel
      title="Subscribers"
      description={
        data
          ? `${data.total.toLocaleString()} of ${data.all_users.toLocaleString()} users opted in. People opt in when they sign up or in their profile settings.`
          : 'People who opted in to product updates.'
      }
      actions={
        <AdminButton icon={Download} loading={exporting} disabled={!data?.total} onClick={exportCsv}>
          Export CSV
        </AdminButton>
      }
      bodyClassName="p-0"
    >
      <div className="border-b border-slate-100 p-4">
        <SearchInput
          value={search}
          onChange={(v) => {
            setSearch(v)
            setPage(1)
          }}
          placeholder="Search name or email…"
          className="max-w-sm"
        />
      </div>
      <Table>
        <thead>
          <tr>
            <Th>Email</Th>
            <Th>Name</Th>
            <Th>Opted in</Th>
            <Th>Joined</Th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          <TableState colSpan={4} loading={isLoading} error={error} empty={data?.items.length === 0} emptyText="No subscribers yet." />
          {data?.items.map((s) => (
            <Tr key={s.id}>
              <Td className="font-medium text-slate-900">{s.email}</Td>
              <Td>{s.full_name || '—'}</Td>
              <Td>{formatDate(s.opted_in_at)}</Td>
              <Td>{formatDate(s.created_at)}</Td>
            </Tr>
          ))}
        </tbody>
      </Table>
      {data && data.pages > 1 && <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} />}
    </Panel>
  )
}

function History() {
  const [kind, setKind] = useState('')
  const [page, setPage] = useState(1)
  const [open, setOpen] = useState<EmailCampaign | null>(null)
  const { data, isLoading, error } = useQuery({
    queryKey: ['admin', 'email-campaigns', kind, page],
    queryFn: () => adminApi.emailCampaigns({ kind: kind || undefined, page }),
    placeholderData: keepPreviousData,
    // A newsletter sends in the background: keep its progress current.
    refetchInterval: (q) => (q.state.data?.items.some((c) => c.status === 'sending') ? 3000 : false),
  })

  return (
    <Panel
      title="Sent emails"
      description="Newsletters and direct emails sent from this console."
      actions={
        <FilterSelect
          label="Type"
          value={kind}
          onChange={(v) => {
            setKind(v)
            setPage(1)
          }}
          options={[
            { value: '', label: 'All' },
            { value: 'newsletter', label: 'Newsletters' },
            { value: 'direct', label: 'Direct emails' },
          ]}
        />
      }
      bodyClassName="p-0"
    >
      <Table>
        <thead>
          <tr>
            <Th>Subject</Th>
            <Th>To</Th>
            <Th>Status</Th>
            <Th>Delivered</Th>
            <Th>Sent by</Th>
            <Th>When</Th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          <TableState colSpan={6} loading={isLoading} error={error} empty={data?.items.length === 0} emptyText="Nothing sent yet." />
          {data?.items.map((c) => (
            <Tr key={c.id} onClick={() => setOpen(c)}>
              <Td className="max-w-xs truncate font-medium text-slate-900">{c.subject}</Td>
              <Td>{c.kind === 'newsletter' ? <Badge tone="brand">Newsletter</Badge> : c.recipient_email || '—'}</Td>
              <Td>
                <CampaignStatus c={c} />
              </Td>
              <Td>
                {c.sent_count.toLocaleString()} / {c.recipient_count.toLocaleString()}
                {c.failed_count > 0 && <span className="ml-1 text-rose-600">({c.failed_count} failed)</span>}
              </Td>
              <Td>{c.sent_by || '—'}</Td>
              <Td>{formatDate(c.created_at, true)}</Td>
            </Tr>
          ))}
        </tbody>
      </Table>
      {data && data.pages > 1 && <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} />}

      <Dialog
        open={!!open}
        onClose={() => setOpen(null)}
        wide
        title={open?.subject}
        description={
          open && (
            <>
              {open.kind === 'newsletter' ? 'Newsletter' : `To ${open.recipient_email}`} · {formatDate(open.created_at, true)}
              {open.sent_by && ` · by ${open.sent_by}`}
            </>
          )
        }
        footer={<AdminButton onClick={() => setOpen(null)}>Close</AdminButton>}
      >
        {open && (
          <div className="space-y-3">
            {open.status !== 'sent' && open.status !== 'sending' && (
              <Callout tone={open.status === 'failed' ? 'danger' : 'warning'}>
                {open.failed_count.toLocaleString()} of {open.recipient_count.toLocaleString()} could not be delivered. Check
                Email delivery in Settings.
              </Callout>
            )}
            {open.preview && (
              <p className="text-xs text-slate-500">
                Inbox preview line: <span className="text-slate-700">{open.preview}</span>
              </p>
            )}
            <p className="whitespace-pre-wrap rounded-lg bg-slate-50 p-4 text-sm leading-relaxed text-slate-700">{open.body}</p>
          </div>
        )}
      </Dialog>
    </Panel>
  )
}

export default function AdminEmailsPage() {
  // Same query as the subscribers table's first page, so the count is shared.
  const { data } = useQuery({
    queryKey: ['admin', 'subscribers', '', 1],
    queryFn: () => adminApi.subscribers({ page: 1 }),
  })
  return (
    <div>
      <PageHeader
        title="Emails"
        description="Send product updates to newsletter subscribers. To email one person, open them under Users and choose Send email."
      />
      <div className="space-y-6">
        <Composer subscribers={data?.total} />
        <Subscribers />
        <History />
      </div>
    </div>
  )
}
