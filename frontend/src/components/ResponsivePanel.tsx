import { useEffect, useRef, useSyncExternalStore } from 'react'
import type { ReactNode } from 'react'

const subscribe = (listener: () => void) => { window.addEventListener('resize', listener); return () => window.removeEventListener('resize', listener) }
export function useViewportWidth() { return useSyncExternalStore(subscribe, () => window.innerWidth, () => 1440) }

export function ResponsivePanel({ label, modal, close, children, side }: {
  label: string; modal: boolean; close: () => void; children: ReactNode; side: 'left' | 'right'
}) {
  const panel = useRef<HTMLDivElement>(null)
  const dismiss = useRef(close)
  useEffect(() => { dismiss.current = close }, [close])
  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const node = panel.current
    if (!node) return
    const focusables = () => [...node.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled):not([type=hidden]), summary, a[href], textarea:not(:disabled), select:not(:disabled), [tabindex="0"]')].filter(element => element.getClientRects().length > 0 || !('ResizeObserver' in window))
    const blocked = modal ? [...document.querySelectorAll<HTMLElement>('.status-header, .commerce-header, .mode-notice, .chat-pane, .workbench-center, .workbench-business-pane, .composer, .workbench-approval-bar, .workbench-aside, .workbench-side-panel, .workspace > .session-sidebar')].filter(element => !node.contains(element) && !element.contains(node)) : []
    const oldInert = blocked.map(element => element.inert)
    blocked.forEach(element => { element.inert = true })
    if (modal) (focusables()[0] ?? node).focus()
    const keydown = (event: KeyboardEvent) => {
      // A native detail dialog may cover this task panel through a portal.
      // Let the top dialog own Escape and focus until it closes.
      const topDialog = document.querySelector('dialog[open]')
      if (event.defaultPrevented || topDialog && !node.contains(topDialog)) return
      if (event.key === 'Escape') { event.preventDefault(); dismiss.current(); return }
      if (event.key !== 'Tab' || !modal) return
      const items = focusables(), first = items[0] ?? node, last = items.at(-1) ?? node
      if (event.shiftKey && (document.activeElement === first || !node.contains(document.activeElement))) { event.preventDefault(); last.focus() }
      else if (!event.shiftKey && (document.activeElement === last || !node.contains(document.activeElement))) { event.preventDefault(); first.focus() }
    }
    document.addEventListener('keydown', keydown)
    return () => {
      document.removeEventListener('keydown', keydown)
      blocked.forEach((element, index) => { element.inert = oldInert[index] })
      if (previous?.isConnected) previous.focus()
    }
  }, [modal])
  return <div className={`${modal ? 'drawer-backdrop' : 'inline-panel'} panel-${side}`} onMouseDown={event => {
    if (modal && event.target === event.currentTarget) close()
  }}>
    <div ref={panel} className="panel-content" role={modal ? 'dialog' : undefined} aria-modal={modal || undefined} aria-label={modal ? label : undefined} tabIndex={-1}>
      {side === 'right' ? <div className="panel-header"><h2>{label}</h2><button className="subtle" aria-label={`关闭${label}`} onClick={close}>关闭 <span aria-hidden="true">×</span></button></div> : <button className="panel-close subtle" aria-label={`关闭${label}`} onClick={close}>关闭 <span aria-hidden="true">×</span></button>}
      {side === 'right' ? <div className="panel-scroll-body">{children}</div> : children}
    </div>
  </div>
}
