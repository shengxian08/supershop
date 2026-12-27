import { useLayoutEffect, useRef } from 'react'
import './catalog-proposal-page.css'

type RevealEntry = {
  id: string
  atTop: boolean
  landmarkFocused: boolean
  awaitingFocus: boolean
  phase: 'waiting' | 'blocked' | 'pausing' | 'moving' | 'finished' | 'cancelled'
}

const inputEvents = ['wheel', 'touchstart', 'pointerdown', 'mousedown', 'keydown', 'click', 'focusin', 'input', 'change'] as const
const navigationEvents = ['resize', 'orientationchange', 'popstate', 'hashchange', 'pagehide', 'blur'] as const
const captureInput = { capture: true, passive: true }
const padding = 24
const pauseDuration = 1000
const movementDuration = 1000

function scrollingAncestor(panel: HTMLElement): HTMLElement {
  for (let node: HTMLElement | null = panel; node && node !== document.body && node !== document.documentElement; node = node.parentElement) {
    if (/(auto|scroll|overlay)/.test(getComputedStyle(node).overflowY)) return node
  }
  return (document.scrollingElement ?? document.documentElement) as HTMLElement
}

function viewport(scroller: HTMLElement) {
  const isDocument = scroller === document.scrollingElement || scroller === document.documentElement
  return isDocument
    ? { top: 0, height: document.documentElement.clientHeight || window.innerHeight }
    : { top: scroller.getBoundingClientRect().top + scroller.clientTop, height: scroller.clientHeight }
}

function scrollInstantly(scroller: HTMLElement, top: number) {
  if (typeof scroller.scrollTo === 'function') scroller.scrollTo({ top, behavior: 'instant' })
  else scroller.scrollTop = top
}

/** The caller enables only an explicit selected entry and marks its matching pending detail ready. */
export function useProposalAutoReveal({ proposalId, ready, enabled, entrySelector = '.catalog-proposal-page', startAtTop = false }: { proposalId?: string; ready: boolean; enabled: boolean; entrySelector?: string; startAtTop?: boolean }) {
  const panelRef = useRef<HTMLElement>(null)
  const actionsRef = useRef<HTMLDivElement>(null)
  const revealSpaceRef = useRef<HTMLDivElement>(null)
  const entryRef = useRef<RevealEntry | null>(null)

  useLayoutEffect(() => {
    if (!proposalId) { if (entryRef.current) entryRef.current.phase = 'cancelled'; return }
    if (entryRef.current?.id !== proposalId) entryRef.current = { id: proposalId, atTop: false, landmarkFocused: false, awaitingFocus: false, phase: 'waiting' }
    const entry = entryRef.current
    if (!enabled) { entry.phase = 'cancelled'; return }
    if (entry.phase === 'cancelled' || entry.phase === 'finished') return
    if (!ready && entry.phase !== 'waiting' && entry.phase !== 'blocked') { entry.phase = 'cancelled'; return }
    const panel = panelRef.current
    if (!panel) { entry.phase = 'cancelled'; return }
    const page = panel.closest<HTMLElement>(entrySelector) ?? panel
    const scroller = scrollingAncestor(panel)
    if (!entry.atTop) {
      const visible = viewport(scroller)
      const pageTop = startAtTop || scroller === page || !scroller.contains(page) ? 0 : scroller.scrollTop + page.getBoundingClientRect().top - visible.top
      scrollInstantly(scroller, Math.max(0, Math.min(pageTop, Math.max(0, scroller.scrollHeight - visible.height))))
      entry.atTop = true
    }

    const motion = window.matchMedia?.('(prefers-reduced-motion: reduce)')
    // An initially reduced entry waits for the user's preference to change.
    if (motion?.matches && entry.phase === 'waiting') entry.phase = 'blocked'
    if (document.visibilityState === 'hidden' && !motion?.matches && entry.phase !== 'blocked') { entry.phase = 'cancelled'; return }
    let ownedTop = scroller.scrollTop
    let active = true, timer: ReturnType<typeof setTimeout> | undefined, frame: number | undefined
    const clearWork = () => {
      clearTimeout(timer)
      if (frame !== undefined) cancelAnimationFrame(frame)
      timer = undefined; frame = undefined
    }
    const detach = () => {
      inputEvents.forEach(event => window.removeEventListener(event, interact, captureInput))
      navigationEvents.forEach(event => window.removeEventListener(event, navigation))
      window.removeEventListener('focus', focused)
      document.removeEventListener('visibilitychange', hidden)
      motion?.removeEventListener('change', preference)
      scroller.removeEventListener('scroll', scrolled)
    }
    const cancel = () => { entry.phase = 'cancelled'; clearWork(); detach() }
    const interact = (event: Event) => {
      // The route focuses this landmark once for keyboard/readers before motion starts.
      if (event.type === 'focusin' && event.target === page && page.matches(entrySelector) && !entry.landmarkFocused && (entry.phase === 'waiting' || entry.phase === 'blocked' || entry.phase === 'pausing')) {
        entry.landmarkFocused = true
        return
      }
      cancel()
    }
    const scrolled = () => { if (Math.abs(scroller.scrollTop - ownedTop) > 1) cancel() }
    const blocked = () => entry.phase === 'blocked' || entry.phase === 'waiting' && !!motion?.matches
    const resume = () => {
      if (entry.phase === 'blocked' && !motion?.matches && document.visibilityState !== 'hidden' && !entry.awaitingFocus) start()
    }
    const navigation = (event: Event) => {
      if (event.type === 'blur' && blocked()) { entry.phase = 'blocked'; entry.awaitingFocus = true; return }
      cancel()
    }
    const focused = () => { if (entry.phase === 'blocked') { entry.awaitingFocus = false; resume() } }
    const hidden = () => {
      if (document.visibilityState === 'hidden') {
        if (blocked()) entry.phase = 'blocked'
        else cancel()
      } else resume()
    }
    const preference = () => {
      if (motion?.matches) {
        if (entry.phase === 'waiting' || entry.phase === 'blocked') entry.phase = 'blocked'
        else cancel()
      } else resume()
    }
    const current = () => active && entryRef.current === entry && entry.phase !== 'cancelled' && panel.isConnected && scroller.isConnected
    const complete = () => { entry.phase = 'finished'; detach() }

    // Capture before a button click and listen during loading, so a late read cannot steal the page.
    inputEvents.forEach(event => window.addEventListener(event, interact, captureInput))
    navigationEvents.forEach(event => window.addEventListener(event, navigation))
    window.addEventListener('focus', focused)
    document.addEventListener('visibilitychange', hidden)
    motion?.addEventListener('change', preference)
    scroller.addEventListener('scroll', scrolled, { passive: true })

    const start = () => {
      if (!ready || !current() || entry.phase === 'finished' || entry.phase === 'moving') return
      if (motion?.matches || document.visibilityState === 'hidden' || entry.awaitingFocus) { entry.phase = 'blocked'; return }
      const actions = actionsRef.current
      if (!actions || !panel.contains(actions)) complete()
      else {
        entry.phase = 'pausing'
        timer = setTimeout(() => {
          timer = undefined
          if (!current() || !actions.isConnected) return
          const visible = viewport(scroller)
          const panelRect = panel.getBoundingClientRect(), actionsRect = actions.getBoundingClientRect()
          const from = scroller.scrollTop
          const destination = Math.max(0, Math.max(
            from + panelRect.top - visible.top - padding,
            from + actionsRect.bottom - visible.top - visible.height + padding,
          ))
          const space = revealSpaceRef.current
          const missingRange = Math.max(0, Math.ceil(destination - Math.max(0, scroller.scrollHeight - visible.height)))
          // A large viewport may fit every control, but the requested entrance
          // still aligns the review heading. Keep its runway inside this entry.
          if (missingRange && space?.isConnected && panel.contains(space)) {
            // scrollHeight is at least clientHeight, so it hides any empty
            // viewport below short content. Fill that gap before adding range.
            const emptyViewport = Math.max(0, visible.top + visible.height - space.getBoundingClientRect().top)
            space.style.height = `${missingRange + Math.ceil(emptyViewport)}px`
          }
          const target = Math.min(destination, Math.max(0, scroller.scrollHeight - visible.height))
          if (target <= from + 1) { complete(); return }
          let startedAt: number | undefined
          const move = (timestamp: number) => {
            frame = undefined
            if (!current()) return
            entry.phase = 'moving'
            startedAt ??= timestamp
            const progress = Math.min(1, Math.max(0, (timestamp - startedAt) / movementDuration))
            const eased = progress * progress * (3 - 2 * progress)
            scrollInstantly(scroller, from + (target - from) * eased)
            ownedTop = scroller.scrollTop
            if (progress < 1) frame = requestAnimationFrame(move)
            else complete()
          }
          frame = requestAnimationFrame(move)
        }, pauseDuration)
      }
    }
    start()

    // Effect replay may re-arm the pause; only a real interaction or state change consumes it.
    return () => { active = false; clearWork(); detach() }
  }, [proposalId, ready, enabled, entrySelector, startAtTop])

  return { panelRef, actionsRef, revealSpaceRef }
}
