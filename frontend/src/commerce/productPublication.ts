export const PRODUCT_PUBLISHED_EVENT = 'commerce-product-published'
function publicationChannel() {
  try { return typeof window.BroadcastChannel === 'function' ? new window.BroadcastChannel(PRODUCT_PUBLISHED_EVENT) : null }
  catch { return null }
}
export function notifyProductPublished(productId: string) {
  window.dispatchEvent(new CustomEvent(PRODUCT_PUBLISHED_EVENT, { detail: { productId } }))
  const channel = publicationChannel()
  try { channel?.postMessage({ productId }) }
  catch { /* Other tabs also revalidate when focused if broadcasts are unavailable. */ }
  finally { channel?.close() }
}
export function watchProductPublication(productId: string, refresh: () => void) {
  const local = (event: Event) => { if ((event as CustomEvent<{ productId?: string }>).detail?.productId === productId) refresh() }
  const channel = publicationChannel()
  if (channel) channel.onmessage = event => { if (event.data?.productId === productId) refresh() }
  window.addEventListener(PRODUCT_PUBLISHED_EVENT, local)
  return () => { window.removeEventListener(PRODUCT_PUBLISHED_EVENT, local); channel?.close() }
}
