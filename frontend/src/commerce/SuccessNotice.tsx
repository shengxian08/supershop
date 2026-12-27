import { createContext, useCallback, useContext, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { createPortal } from 'react-dom'
import './success-notice.css'

interface Feedback { eventKey: string; title: string; detail?: string }
const FeedbackContext = createContext<((feedback: Feedback) => void) | null>(null)
const lifetime = 2600
const ignoreFeedback = () => {}

// Imperative emitters are called only after validating a mutation receipt.
export function useSuccessFeedback() { return useContext(FeedbackContext) ?? ignoreFeedback }

// One host belongs to the authenticated workspace, not to the form that closes.
export function SuccessFeedbackProvider({ children }: { children: ReactNode }) {
  const [feedback, setFeedback] = useState<Feedback | null>(null)
  const seen = useRef(new Set<string>())
  const notify = useCallback((next: Feedback) => {
    const key = `${next.eventKey}:${next.title}`
    if (seen.current.has(key)) return
    seen.current.add(key)
    setFeedback(next)
  }, [])
  const dismiss = useCallback(() => setFeedback(null), [])
  return <FeedbackContext value={notify}>{children}{feedback && <SuccessOverlay key={`${feedback.eventKey}:${feedback.title}`} {...feedback} dismiss={dismiss} />}</FeedbackContext>
}

// Render only for a verified action receipt. Reading saved business state must
// never mount this trigger. Stable receipt keys also prevent history replays.
export function SuccessNotice({ title, detail, eventKey }: { title: string; detail?: string; eventKey?: string }) {
  const notify = useContext(FeedbackContext), instance = useId()
  const [local, setLocal] = useState<Feedback | null>(null)
  const seen = useRef('')
  const dismiss = useCallback(() => setLocal(null), [])
  useEffect(() => {
    const next = { eventKey: eventKey ?? instance, title, detail }
    const key = `${next.eventKey}:${title}`
    if (seen.current === key) return
    seen.current = key
    if (notify) notify(next)
    else setLocal(next)
  }, [notify, instance, eventKey, title, detail])
  return !notify && local ? <SuccessOverlay key={`${local.eventKey}:${local.title}`} {...local} dismiss={dismiss} /> : null
}

function SuccessOverlay({ title, detail, dismiss }: Feedback & { dismiss: () => void }) {
  const ref = useRef<HTMLDivElement>(null)
  const [container, setContainer] = useState<HTMLElement>(() => currentModal())
  const previousDialogs = useRef(new Set<HTMLElement>(document.querySelectorAll('dialog[open]')))
  useLayoutEffect(() => {
    // Keep the non-modal feedback inside the active modal's accessible subtree.
    // Once it closes, move the same receipt to the page without resetting time.
    const initial = currentModal()
    if (initial !== document.body) previousDialogs.current.add(initial)
    setContainer(initial)
    const watch = new MutationObserver(() => {
      for (const dialog of previousDialogs.current) {
        if (!dialog.isConnected || !dialog.hasAttribute('open')) previousDialogs.current.delete(dialog)
      }
      const next = currentModal()
      if (next !== document.body && !previousDialogs.current.has(next)) dismiss()
      else setContainer(next)
    })
    watch.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['open'] })
    return () => watch.disconnect()
  }, [container, dismiss])
  useLayoutEffect(() => {
    const layer = ref.current
    if (!layer?.isConnected) return
    // A large z-index cannot cover a native modal dialog. A manual popover uses
    // the browser's top layer without opening another modal or moving focus.
    if (typeof layer.showPopover === 'function') layer.showPopover()
    else { layer.dataset.fallback = 'true'; layer.style.display = 'grid' }
    return () => { if (layer.isConnected && typeof layer.hidePopover === 'function') layer.hidePopover() }
  }, [container])
  useEffect(() => {
    const timer = setTimeout(dismiss, lifetime)
    const interact = (event: Event) => {
      if (event.target instanceof Node && !ref.current?.contains(event.target)) dismiss()
    }
    document.addEventListener('pointerdown', interact, true)
    document.addEventListener('keydown', interact, true)
    return () => {
      clearTimeout(timer)
      document.removeEventListener('pointerdown', interact, true)
      document.removeEventListener('keydown', interact, true)
    }
  }, [dismiss])
  return createPortal(<div ref={ref} popover="manual" role="status" aria-live="polite" aria-atomic="true" className="commerce-success-layer"
    onClick={event => event.stopPropagation()} onKeyDown={event => event.stopPropagation()}>
    <div className="commerce-success-notice">
      <button type="button" className="commerce-success-close" aria-label="关闭成功提示" onClick={dismiss}>×</button>
      <svg viewBox="0 0 64 64" aria-hidden="true"><circle cx="32" cy="32" r="30" /><path d="m18 32 9 9 19-20" /></svg>
      <strong>{title}</strong>{detail && <p>{detail}</p>}
    </div>
  </div>, container)
}

function currentModal(): HTMLElement {
  return [...document.querySelectorAll<HTMLDialogElement>('dialog[open]')].at(-1) ?? document.body
}
