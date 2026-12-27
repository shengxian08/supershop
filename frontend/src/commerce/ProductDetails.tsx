import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { CommerceError } from './api'
import type { CommerceApi, PublishedProduct } from './api'
import { ShopProductDialog } from './ShopProductDialog'

export function ProductDetails({ id, api, onClose, onAsk }: {
  id: string; api: CommerceApi; onClose: () => void; onAsk: (product: PublishedProduct) => void
}) {
  const [product, setProduct] = useState<(PublishedProduct & { description: string }) | null>(null)
  const [error, setError] = useState(''), [loading, setLoading] = useState(true), [retry, setRetry] = useState(0)
  const focus = useRef(document.activeElement instanceof HTMLElement ? document.activeElement : null)
  const read = useCallback(() => setRetry(value => value + 1), [])
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setProduct(null); setError('')
    void api.published(id, controller.signal).then(value => {
      if (value.product_id !== id) throw new CommerceError(0, 'invalid')
      if (!controller.signal.aborted) setProduct(value)
    })
      .catch(cause => { if (!controller.signal.aborted) setError(cause instanceof CommerceError ? cause.message : '暂时无法读取商品，请重试。') })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [api, id, retry])
  return createPortal(<ShopProductDialog product={product} loading={loading} error={error} onClose={onClose} onRetry={read} returnFocus={focus.current} onAsk={() => { if (product) onAsk(product) }} />, document.body)
}
