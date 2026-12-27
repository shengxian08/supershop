import { isUuid } from '../api/contracts'

// Hints carry no order facts or customer data. Receivers re-read their own
// authenticated APIs; a broadcast can never clear a badge or change a status.
export const ORDER_CHANGED_EVENT = 'commerce-order-changed'
function channel() {
  try { return typeof window.BroadcastChannel === 'function' ? new window.BroadcastChannel(ORDER_CHANGED_EVENT) : null }
  catch { return null }
}
export function notifyOrderChanged(orderId: string) {
  if (!isUuid(orderId)) return
  window.dispatchEvent(new CustomEvent(ORDER_CHANGED_EVENT, { detail: { orderId } }))
  const broadcast = channel()
  try { broadcast?.postMessage({ orderId }) }
  catch { /* Periodic, focus and online reads recover unavailable broadcasts. */ }
  finally { broadcast?.close() }
}
export function watchOrderChanges(refresh: () => void) {
  const valid = (value: unknown) => !!value && typeof value === 'object' && 'orderId' in value && isUuid(value.orderId)
  const local = (event: Event) => { if (valid((event as CustomEvent<unknown>).detail)) refresh() }
  const broadcast = channel()
  if (broadcast) broadcast.onmessage = event => { if (valid(event.data)) refresh() }
  window.addEventListener(ORDER_CHANGED_EVENT, local)
  return () => { window.removeEventListener(ORDER_CHANGED_EVENT, local); broadcast?.close() }
}
