import { useId, useLayoutEffect, useRef } from 'react'
import type { ReactNode } from 'react'
import { createPortal } from 'react-dom'
import './aftersale-dialog.css'

const scrollLocks = new Set<HTMLDialogElement>()
let originalOverflow = ''

export function AftersaleDialog({ open, busy, onClose, actions, children, heading = '售后详情' }: {
  open: boolean; busy: boolean; onClose: () => void; actions?: ReactNode; children: ReactNode; heading?: string
}) {
  const ref = useRef<HTMLDialogElement>(null), title = useId()
  useLayoutEffect(() => {
    const dialog = ref.current
    if (!open || !dialog) return
    if (!scrollLocks.size) originalOverflow = document.body.style.overflow
    scrollLocks.add(dialog)
    document.body.style.overflow = 'hidden'; dialog.showModal()
    return () => {
      if (dialog.open) dialog.close()
      scrollLocks.delete(dialog)
      if (!scrollLocks.size) document.body.style.overflow = originalOverflow
    }
  }, [open])
  function close() { if (!busy) onClose() }
  return createPortal(<dialog ref={ref} className="aftersale-dialog" aria-labelledby={title} aria-modal="true"
    onCancel={event => { if (event.target === event.currentTarget) { event.preventDefault(); close() } }} onKeyDown={event => {
      if (!event.currentTarget.contains(event.target as Node)) return
      if (event.key !== 'Tab') return
      const controls = [...event.currentTarget.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], summary, [tabindex="0"]')].filter(node => node.getClientRects().length > 0)
      const first = controls[0], last = controls.at(-1)
      if (event.shiftKey && document.activeElement === first && last) { event.preventDefault(); last.focus() }
      else if (!event.shiftKey && document.activeElement === last && first) { event.preventDefault(); first.focus() }
    }} onClick={event => {
      if (event.target !== event.currentTarget) return
      const box = event.currentTarget.getBoundingClientRect()
      if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) close()
    }}>
    <div className="aftersale-dialog-shell"><header className="aftersale-dialog-header"><h2 id={title}>{heading}</h2><div>{actions}<button type="button" className="aftersale-dialog-close" aria-label={`关闭${heading}`} disabled={busy} onClick={close}>×</button></div></header>
      <div className="aftersale-dialog-body">{children}</div>
    </div>
  </dialog>, document.body)
}
