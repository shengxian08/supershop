import { useLayoutEffect, useRef } from 'react'
import type { ReactNode } from 'react'
import type { PublishedProduct } from './api'
import { money } from '../components/ResultCards'
import { displayProductName } from '../components/resultFormatting'
import { ProductPhoto } from './ProductImages'
import { ProductSpecifications } from '../components/ProductSpecifications'

export function ShopProductDialog({ product, loading, error, onClose, onRetry, onAsk, onAdd, addPending = false, addFeedback, returnFocus }: {
  product: (PublishedProduct & { description: string }) | null; loading: boolean; error: string
  onClose: () => void; onRetry: () => void; onAsk: (id: string) => void
  onAdd?: (id: string) => void; addPending?: boolean; addFeedback?: ReactNode; returnFocus: HTMLElement | null
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const feedbackRef = useRef<HTMLDivElement>(null), previousFeedback = useRef('')
  useLayoutEffect(() => {
    const dialog = ref.current
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    if (dialog && !dialog.open) { dialog.showModal(); dialog.querySelector('button')?.focus() }
    return () => { if (dialog?.open) dialog.close(); document.body.style.overflow = overflow; returnFocus?.focus({ preventScroll: true }) }
  }, [returnFocus])
  useLayoutEffect(() => {
    const node = feedbackRef.current, text = node?.textContent ?? ''
    // A receipt may be below the button on a small screen. Reveal new feedback
    // within the existing modal without changing focus or resetting its scroll.
    if (text && text !== previousFeedback.current && ref.current?.open) node?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
    previousFeedback.current = text
  }, [addFeedback])
  return <dialog ref={ref} className="shop-dialog" aria-label={product ? displayProductName(product.name) : '商品详情'} onCancel={event => { event.preventDefault(); onClose() }}
    onKeyDown={event => {
      if (event.key === 'Escape') { event.preventDefault(); onClose(); return }
      if (event.key !== 'Tab') return
      const controls = [...event.currentTarget.querySelectorAll<HTMLElement>('button:not(:disabled), a[href], input:not(:disabled), textarea:not(:disabled), [tabindex="0"]')].filter(node => node.getClientRects().length > 0)
      const first = controls[0], last = controls.at(-1)
      if (event.shiftKey && document.activeElement === first && last) { event.preventDefault(); last.focus() }
      else if (!event.shiftKey && document.activeElement === last && first) { event.preventDefault(); first.focus() }
    }}>
    <button className="shop-dialog-close" type="button" onClick={onClose} aria-label="关闭详情">×</button>
    {loading && <p role="status">正在读取商品详情…</p>}
    {error && <div className="shop-dialog-error"><p role="alert">{error}</p><button type="button" onClick={onRetry}>重试读取详情</button></div>}
    {product && !loading && !error && <div className="shop-dialog-content">
      <div className="shop-dialog-photo">
        <div className="shop-dialog-primary">{product.images[0] ? <ProductPhoto image={product.images[0]} productId={product.product_id} />
          : <div className="photo-unavailable" role="img" aria-label={`${displayProductName(product.name)}暂无商品图片`}>暂无商品图片</div>}</div>
        {product.images.length > 1 && <div className="shop-dialog-thumbs">{product.images.slice(1).map(image =>
          <ProductPhoto key={image.asset_id} image={image} productId={product.product_id} />)}</div>}
      </div>
      <div className="shop-dialog-copy">
        <p className="shop-dialog-sku">SKU: {product.sku}</p><h2>{displayProductName(product.name)}</h2>
        <p className="shop-dialog-price">{money(product.price_minor, product.currency)}</p>
        <p className="shop-dialog-description">{product.description}</p>
        <ProductSpecifications product={product} refreshPublished={false} />
        <div className="shop-dialog-actions">
          {onAdd && <button type="button" className="shop-dialog-add" disabled={addPending} onClick={() => onAdd(product.product_id)}>加入购物车</button>}
          <button type="button" onClick={() => onAsk(product.product_id)}>向 Agent 提问</button>
        </div>
        {addFeedback && <div ref={feedbackRef} className="shop-dialog-cart-feedback">{addFeedback}</div>}
      </div>
    </div>}
  </dialog>
}
