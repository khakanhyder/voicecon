'use client'

import { useEffect, useRef, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { Bold, Heading1, Heading2, Link2, List, Monitor, MousePointerClick, Smartphone } from 'lucide-react'
import { AdminButton, Dialog, Field, errorText, inputClass } from '@/components/admin/ui'
import { adminApi, type EmailMessageBody, type EmailPreview } from '@/lib/admin'
import { cn } from '@/lib/utils'

export const SUBJECT_MAX = 200
export const PREVIEW_MAX = 200
export const BODY_MAX = 20000

/** Why this message can't be sent yet, or null when it can. */
export function messageProblem(m: EmailMessageBody): string | null {
  if (!m.subject.trim()) return 'Add a subject.'
  if (m.subject.length > SUBJECT_MAX) return `Keep the subject under ${SUBJECT_MAX} characters.`
  if ((m.preview ?? '').length > PREVIEW_MAX) return `Keep the preview line under ${PREVIEW_MAX} characters.`
  if (!m.body.trim()) return 'Write the message.'
  if (m.body.length > BODY_MAX) return `Keep the message under ${BODY_MAX.toLocaleString()} characters.`
  return null
}

export const EMPTY_MESSAGE: EmailMessageBody = { subject: '', preview: '', body: '' }

const DRAFT_PREFIX = 'voicecon:admin:email-draft:'

function isBlank(m: EmailMessageBody): boolean {
  return !m.subject.trim() && !(m.preview ?? '').trim() && !m.body.trim()
}

type Stored = { message: EmailMessageBody; id: string | null }

function readDraft(key: string): Stored {
  try {
    const raw = JSON.parse(window.localStorage.getItem(DRAFT_PREFIX + key) || 'null')
    if (!raw || typeof raw !== 'object') return { message: EMPTY_MESSAGE, id: null }
    const text = (v: unknown) => (typeof v === 'string' ? v : '')
    return {
      message: { subject: text(raw.subject), preview: text(raw.preview), body: text(raw.body) },
      id: text(raw.id) || null,
    }
  } catch {
    return { message: EMPTY_MESSAGE, id: null }
  }
}

/**
 * A message that survives a page refresh: kept in this browser's storage
 * under `key` while it is written, and removed once it is sent or cleared.
 * `key` null (no recipient yet) keeps nothing.
 */
export function useEmailDraft(key: string | null) {
  const [message, setMessage] = useState<EmailMessageBody>(EMPTY_MESSAGE)
  // The draft saved on the server that this message is a copy of, if any.
  const [draftId, setDraftId] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const loaded = useRef<string | null>(null)

  useEffect(() => {
    loaded.current = key
    const draft = key ? readDraft(key) : { message: EMPTY_MESSAGE, id: null }
    setMessage(draft.message)
    setDraftId(draft.id)
    setSaved(!isBlank(draft.message))
  }, [key])

  const latest = useRef({ message, draftId })
  latest.current = { message, draftId }

  const write = (m: EmailMessageBody, id: string | null) => {
    if (!key || loaded.current !== key) return
    try {
      if (isBlank(m) && !id) {
        window.localStorage.removeItem(DRAFT_PREFIX + key)
        setSaved(false)
      } else {
        window.localStorage.setItem(DRAFT_PREFIX + key, JSON.stringify({ ...m, id }))
        setSaved(!isBlank(m))
      }
    } catch {
      // Storage full or blocked: the draft just isn't kept.
    }
  }

  // Typing is kept after a short pause.
  useEffect(() => {
    if (!key || loaded.current !== key) return
    const t = setTimeout(() => write(latest.current.message, latest.current.draftId), 400)
    return () => clearTimeout(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, message])

  /** Which saved draft is open is kept at once, so a quick refresh never loses it. */
  const linkDraft = (id: string | null) => {
    setDraftId(id)
    write(latest.current.message, id)
  }

  const clear = () => {
    setMessage(EMPTY_MESSAGE)
    setDraftId(null)
    setSaved(false)
    if (key) {
      try {
        window.localStorage.removeItem(DRAFT_PREFIX + key)
      } catch {
        // ignore
      }
    }
  }

  /** Load a message (a saved draft, or a sent email to reuse). */
  const load = (next: EmailMessageBody, id: string | null) => {
    const m = { ...EMPTY_MESSAGE, ...next, preview: next.preview ?? '' }
    setMessage(m)
    setDraftId(id)
    write(m, id)
  }

  return { message, setMessage, draftId, setDraftId: linkDraft, load, saved, clear, isBlank: isBlank(message) }
}

/** Same subject, preview line and message? */
export function sameMessage(a: EmailMessageBody, b: EmailMessageBody): boolean {
  // The server keeps subject and preview as one line with single spaces.
  const line = (v: string | undefined) => (v ?? '').split(/\s+/).filter(Boolean).join(' ')
  return line(a.subject) === line(b.subject) && line(a.preview) === line(b.preview) && a.body.trim() === b.body.trim()
}

/** "Draft saved · Clear" for a message box. */
export function DraftStatus({ saved, onClear, disabled }: { saved: boolean; onClear: () => void; disabled?: boolean }) {
  if (!saved) return null
  return (
    <span className="text-xs text-slate-500">
      Draft saved in this browser ·{' '}
      <button
        type="button"
        disabled={disabled}
        onClick={() => window.confirm('Clear this draft? What you wrote will be removed.') && onClear()}
        className="font-medium text-slate-600 underline hover:text-slate-900 disabled:opacity-50"
      >
        Clear
      </button>
    </span>
  )
}

type Edit = { text: string; start: number; end: number }

/** Put `prefix` at the start of every line the selection touches. */
function prefixLines(value: string, start: number, end: number, prefix: string): Edit {
  const lineStart = value.lastIndexOf('\n', start - 1) + 1
  const lineEnd = value.indexOf('\n', end) === -1 ? value.length : value.indexOf('\n', end)
  const lines = value
    .slice(lineStart, lineEnd)
    .split('\n')
    // Swap one heading level for another instead of stacking them.
    .map((l) => prefix + l.replace(/^(#{1,2}\s+|[-*•]\s+)/, ''))
    .join('\n')
  const text = value.slice(0, lineStart) + lines + value.slice(lineEnd)
  return { text, start: lineStart, end: lineStart + lines.length }
}

/** Wrap the selection, or insert `placeholder` wrapped and select it. */
function wrap(value: string, start: number, end: number, before: string, after: string, placeholder: string): Edit {
  const inner = value.slice(start, end) || placeholder
  const text = value.slice(0, start) + before + inner + after + value.slice(end)
  return { text, start: start + before.length, end: start + before.length + inner.length }
}

/** A button goes on its own line, with blank lines around it. */
function insertButton(value: string, start: number, end: number): Edit {
  const label = value.slice(start, end).trim() || 'Button text'
  const before = value.slice(0, start).replace(/\s*$/, '')
  const after = value.slice(end).replace(/^\s*/, '')
  const head = before ? before + '\n\n' : ''
  const snippet = `[${label}](https://)`
  const text = head + snippet + (after ? '\n\n' + after : '\n')
  // Select the address so it can be typed straight over.
  const urlStart = head.length + label.length + 3
  return { text, start: urlStart, end: urlStart + 'https://'.length }
}

const TOOLS = [
  { label: 'Heading', icon: Heading1, run: (v: string, s: number, e: number) => prefixLines(v, s, e, '# ') },
  { label: 'Smaller heading', icon: Heading2, run: (v: string, s: number, e: number) => prefixLines(v, s, e, '## ') },
  { label: 'Bullet list', icon: List, run: (v: string, s: number, e: number) => prefixLines(v, s, e, '- ') },
  { label: 'Bold', icon: Bold, run: (v: string, s: number, e: number) => wrap(v, s, e, '**', '**', 'bold text') },
  { label: 'Link', icon: Link2, run: (v: string, s: number, e: number) => wrap(v, s, e, '[', '](https://)', 'link text') },
  { label: 'Button', icon: MousePointerClick, run: insertButton },
]

/** Subject, preview line and body, with a small formatting toolbar. The body is never read as HTML. */
export function EmailMessageFields({
  value,
  onChange,
  disabled,
  rows = 10,
}: {
  value: EmailMessageBody
  onChange: (value: EmailMessageBody) => void
  disabled?: boolean
  rows?: number
}) {
  const area = useRef<HTMLTextAreaElement>(null)

  const apply = (run: (v: string, s: number, e: number) => Edit) => {
    const el = area.current
    if (!el) return
    const edit = run(value.body, el.selectionStart, el.selectionEnd)
    onChange({ ...value, body: edit.text })
    requestAnimationFrame(() => {
      el.focus()
      el.setSelectionRange(edit.start, edit.end)
    })
  }

  return (
    <div className="space-y-4">
      <Field label="Subject">
        <input
          className={inputClass}
          value={value.subject}
          maxLength={SUBJECT_MAX}
          disabled={disabled}
          // A subject is one line: drop any pasted line breaks.
          onChange={(e) => onChange({ ...value, subject: e.target.value.replace(/[\r\n]+/g, ' ') })}
        />
      </Field>
      <Field
        label="Preview line (optional)"
        hint="Shown next to the subject in the inbox list, but not in the email. Without it, inboxes show the first words of the message."
      >
        <input
          className={inputClass}
          value={value.preview ?? ''}
          maxLength={PREVIEW_MAX}
          disabled={disabled}
          placeholder="e.g. Calendar booking is here, and calls just got faster"
          onChange={(e) => onChange({ ...value, preview: e.target.value.replace(/[\r\n]+/g, ' ') })}
        />
      </Field>
      <div>
        <span className="mb-1 block text-xs font-medium text-slate-700">Message</span>
        <div className="overflow-hidden rounded-lg border border-slate-200 focus-within:border-brand-400 focus-within:ring-2 focus-within:ring-brand-100">
          <div className="flex flex-wrap gap-0.5 border-b border-slate-100 bg-slate-50 px-1.5 py-1" role="toolbar" aria-label="Formatting">
            {TOOLS.map((t) => (
              <button
                key={t.label}
                type="button"
                title={t.label}
                aria-label={t.label}
                disabled={disabled}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => apply(t.run)}
                className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs text-slate-600 hover:bg-white hover:text-slate-900 disabled:opacity-40"
              >
                <t.icon className="h-3.5 w-3.5" />
                {t.label === 'Button' && <span>Button</span>}
              </button>
            ))}
          </div>
          <textarea
            ref={area}
            aria-label="Message"
            className="block w-full resize-y border-0 bg-white px-3 py-2 text-sm leading-relaxed text-slate-800 placeholder:text-slate-400 focus:outline-none disabled:bg-slate-50"
            rows={rows}
            value={value.body}
            maxLength={BODY_MAX}
            disabled={disabled}
            onChange={(e) => onChange({ ...value, body: e.target.value })}
          />
        </div>
        <p className="mt-1 text-xs text-slate-500">
          A blank line starts a new paragraph. <code># Heading</code>, <code>- bullet</code>, <code>**bold**</code>,{' '}
          <code>[link text](https://…)</code>; a line with only <code>[Button text](https://…)</code> becomes a button. The
          greeting, logo and footer are added for you.
        </p>
      </div>
    </div>
  )
}

/** "Preview" button plus the dialog that shows the email exactly as it will be sent. */
export function EmailPreviewButton({
  message,
  kind,
  disabled,
}: {
  message: EmailMessageBody
  kind: 'newsletter' | 'direct'
  disabled?: boolean
}) {
  const [shown, setShown] = useState<EmailPreview | null>(null)
  const [width, setWidth] = useState<'desktop' | 'phone'>('desktop')
  const render = useMutation({
    mutationFn: () => adminApi.previewEmail({ ...message, kind }),
    onSuccess: setShown,
  })

  return (
    <>
      <AdminButton icon={Monitor} loading={render.isPending} disabled={disabled} onClick={() => render.mutate()}>
        Preview
      </AdminButton>
      {render.isError && <span className="text-xs text-rose-600">{errorText(render.error)}</span>}
      <Dialog
        open={!!shown}
        onClose={() => setShown(null)}
        wide
        title={shown?.subject}
        description={
          <>
            {message.preview ? <>Inbox preview line: “{message.preview}”. </> : null}
            Shown with your own name; each person sees theirs. Links are disabled here.
          </>
        }
        footer={<AdminButton onClick={() => setShown(null)}>Close</AdminButton>}
      >
        <div className="mb-3 inline-flex rounded-lg border border-slate-200 p-0.5">
          {(
            [
              ['desktop', Monitor, 'Desktop'],
              ['phone', Smartphone, 'Phone'],
            ] as const
          ).map(([key, Icon, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setWidth(key)}
              className={cn(
                'inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium',
                width === key ? 'bg-slate-900 text-white' : 'text-slate-600 hover:bg-slate-100'
              )}
            >
              <Icon className="h-3.5 w-3.5" />
              {label}
            </button>
          ))}
        </div>
        <div className="flex justify-center rounded-lg bg-slate-100 p-2">
          {shown && (
            <iframe
              title="Email preview"
              // No scripts, no navigation: it is only a picture of the email.
              sandbox=""
              srcDoc={shown.html}
              className="h-[60vh] rounded-md border-0 bg-white transition-[width]"
              style={{ width: width === 'phone' ? 375 : '100%' }}
            />
          )}
        </div>
      </Dialog>
    </>
  )
}
