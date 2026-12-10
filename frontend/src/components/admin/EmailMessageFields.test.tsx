import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { sameMessage, useEmailDraft } from './EmailMessageFields'

const KEY = 'voicecon:admin:email-draft:'

describe('useEmailDraft', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    window.localStorage.clear()
  })
  afterEach(() => vi.useRealTimers())

  it('keeps what was written across a page reload', () => {
    const first = renderHook(() => useEmailDraft('newsletter'))
    act(() => first.result.current.setMessage({ subject: 'Hello', preview: '', body: '# News' }))
    act(() => vi.advanceTimersByTime(500))
    expect(first.result.current.saved).toBe(true)
    first.unmount()

    const again = renderHook(() => useEmailDraft('newsletter'))
    expect(again.result.current.message).toEqual({ subject: 'Hello', preview: '', body: '# News' })
    expect(again.result.current.saved).toBe(true)
  })

  it('keeps a separate draft for each person', () => {
    const hook = renderHook(({ k }) => useEmailDraft(k), { initialProps: { k: 'direct:a' as string | null } })
    act(() => hook.result.current.setMessage({ subject: 'To A', preview: '', body: 'a' }))
    act(() => vi.advanceTimersByTime(500))

    hook.rerender({ k: 'direct:b' })
    act(() => vi.advanceTimersByTime(500))
    expect(hook.result.current.message.subject).toBe('')
    expect(window.localStorage.getItem(KEY + 'direct:b')).toBeNull()

    hook.rerender({ k: 'direct:a' })
    expect(hook.result.current.message.subject).toBe('To A')
  })

  it('clear removes the saved draft', () => {
    const hook = renderHook(() => useEmailDraft('newsletter'))
    act(() => hook.result.current.setMessage({ subject: 'S', preview: '', body: 'B' }))
    act(() => vi.advanceTimersByTime(500))
    act(() => hook.result.current.clear())
    act(() => vi.advanceTimersByTime(500))
    expect(window.localStorage.getItem(KEY + 'newsletter')).toBeNull()
    expect(hook.result.current.saved).toBe(false)
  })

  it('ignores a damaged saved draft', () => {
    window.localStorage.setItem(KEY + 'newsletter', '{not json')
    const hook = renderHook(() => useEmailDraft('newsletter'))
    expect(hook.result.current.message).toEqual({ subject: '', preview: '', body: '' })
  })

  it('remembers which saved draft is open after a reload', () => {
    const first = renderHook(() => useEmailDraft('newsletter'))
    act(() => first.result.current.load({ subject: 'S', preview: '', body: 'B' }, 'draft-1'))
    act(() => vi.advanceTimersByTime(500))
    first.unmount()

    const again = renderHook(() => useEmailDraft('newsletter'))
    expect(again.result.current.draftId).toBe('draft-1')
    act(() => again.result.current.clear())
    expect(again.result.current.draftId).toBeNull()
  })
})

describe('useEmailDraft after Save', () => {
  beforeEach(() => window.localStorage.clear())

  it('keeps the saved draft open through an immediate refresh', () => {
    const first = renderHook(() => useEmailDraft('newsletter'))
    act(() => first.result.current.setMessage({ subject: 'S', preview: '', body: 'B' }))
    act(() => first.result.current.setDraftId('draft-9'))
    first.unmount() // no pause at all before the "refresh"

    const again = renderHook(() => useEmailDraft('newsletter'))
    expect(again.result.current.draftId).toBe('draft-9')
    expect(again.result.current.message.subject).toBe('S')
  })
})

describe('sameMessage', () => {
  it('matches what the server keeps', () => {
    expect(sameMessage({ subject: ' New  update ', preview: '', body: 'Hi\n' }, { subject: 'New update', preview: '', body: 'Hi' })).toBe(true)
    expect(sameMessage({ subject: 'A', preview: '', body: 'x' }, { subject: 'A', preview: '', body: 'y' })).toBe(false)
  })
})
