import { useEffect, useState } from 'react'
import { boundedOrderReferences } from './purchaseState'
import type { OrderReference } from './purchaseState'

/** Visible customer surfaces share bounded owner-scoped reads; no model or writes. */
export function useOrderStatusSync(read: (references: readonly OrderReference[], signal: AbortSignal) => Promise<void>, references: readonly OrderReference[], enabled: boolean, interval = 5000) {
  const key = JSON.stringify(boundedOrderReferences(references))
  const [unavailable, setUnavailable] = useState(false)
  useEffect(() => {
    const current = JSON.parse(key) as OrderReference[]
    if (!enabled || !current.length) { setUnavailable(false); return }
    const controller = new AbortController()
    let running = false, timer: ReturnType<typeof setTimeout> | undefined
    async function refresh() {
      if (controller.signal.aborted || running || document.visibilityState === 'hidden') return
      clearTimeout(timer); running = true
      try { await read(current, controller.signal); if (!controller.signal.aborted) setUnavailable(false) }
      catch { if (!controller.signal.aborted) setUnavailable(true) }
      finally {
        running = false
        if (!controller.signal.aborted) timer = setTimeout(() => void refresh(), interval)
      }
    }
    const visible = () => { clearTimeout(timer); if (document.visibilityState !== 'hidden') void refresh() }
    window.addEventListener('focus', visible); document.addEventListener('visibilitychange', visible)
    void refresh()
    return () => { controller.abort(); clearTimeout(timer); window.removeEventListener('focus', visible); document.removeEventListener('visibilitychange', visible) }
  }, [read, key, enabled, interval])
  return unavailable
}
