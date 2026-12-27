import { useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import type { RefObject } from 'react'
import type { DiscussionPreview as Preview } from '../context/UiContext'
import { ProductThumbnail } from '../commerce/ProductPhoto'
import { money } from './ResultCards'
import { displayProductName } from './resultFormatting'

export function DiscussionPreview({ value, anchor, id, onMouseEnter, onMouseLeave }: { value: Preview; anchor: RefObject<HTMLSpanElement | null>; id: string; onMouseEnter: () => void; onMouseLeave: () => void }) {
  const panel = useRef<HTMLDivElement>(null)
  const [position, setPosition] = useState({ top: 0, left: 0, width: 320 })
  useLayoutEffect(() => {
    const place = () => {
      const box = anchor.current?.getBoundingClientRect(), node = panel.current
      if (!box || !node) return
      const width = Math.min(360, window.innerWidth - 24), height = node.getBoundingClientRect().height
      const above = box.top - height - 10
      const next = { width, left: Math.max(12, Math.min(box.left, window.innerWidth - width - 12)), top: Math.max(12, above >= 12 ? above : Math.min(box.bottom + 10, window.innerHeight - height - 12)) }
      setPosition(old => JSON.stringify(old) === JSON.stringify(next) ? old : next)
    }
    place(); window.addEventListener('resize', place); window.addEventListener('scroll', place, true)
    return () => { window.removeEventListener('resize', place); window.removeEventListener('scroll', place, true) }
  }, [anchor, value])
  return createPortal(<div id={id} ref={panel} role="tooltip" className="discussion-preview" style={position} onMouseEnter={onMouseEnter} onMouseLeave={onMouseLeave}>
    <strong>{value.kind === 'aftersale' ? '售后商品' : '订单商品'}</strong>
    {value.status && <p>{value.status}</p>}
    {value.products.length ? value.products.map(product => <div className="discussion-preview-product" key={product.product_id}>
      <ProductThumbnail product={product} /><div><strong>{displayProductName(product.name)}</strong><p>{product.sku}</p><p>数量 × {product.quantity}</p>
        {product.unit_price_minor !== undefined && product.currency && <p>单价 {money(product.unit_price_minor, product.currency)}</p>}</div>
    </div>) : <p>商品信息尚未加载，可打开详情核对。</p>}
    {value.amount_minor !== undefined && value.currency && <p className="discussion-preview-total">{value.amount_label ?? '金额'} <strong>{money(value.amount_minor, value.currency)}</strong></p>}
  </div>, document.body)
}
