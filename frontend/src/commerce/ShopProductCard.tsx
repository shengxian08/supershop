import type { PublishedProduct } from './api'
import type { ReactNode } from 'react'
import { money } from '../components/ResultCards'
import { displayProductName } from '../components/resultFormatting'
import { ProductPhoto } from './ProductImages'

export function ShopProductCard({ product, onOpen, onAdd, addPending, addFeedback, onDiscuss, discussionSelected = false, discussionDisabled = false }: {
  product: PublishedProduct; onOpen: (id: string, trigger: HTMLElement) => void
  onAdd?: (id: string) => void; addPending: boolean; addFeedback?: ReactNode
  onDiscuss?: (id: string) => void; discussionSelected?: boolean; discussionDisabled?: boolean
}) {
  const open = (event: React.MouseEvent<HTMLButtonElement>) => onOpen(product.product_id, event.currentTarget)
  return <article className="shop-card">
    <button className="shop-card-photo" type="button" aria-label={`查看${displayProductName(product.name)}详情`} onClick={open}>
      {product.images[0] ? <ProductPhoto key={product.images[0].asset_id} image={product.images[0]} productId={product.product_id} />
        : <span className="photo-unavailable" role="img" aria-label={`${displayProductName(product.name)}暂无商品图片`}>暂无商品图片</span>}
    </button>
    <div className="shop-card-copy">
      <button className="shop-card-title" type="button" onClick={open}>{displayProductName(product.name)}</button>
      <span className="shop-card-price">{money(product.price_minor, product.currency)}</span>
      <small>SKU: {product.sku}</small>
      {onAdd && <button className="shop-card-add" type="button" disabled={addPending} onClick={() => onAdd(product.product_id)}>加入购物车</button>}
      {addFeedback}
      {onDiscuss && <button className="shop-card-discuss" type="button" aria-label={`讨论${displayProductName(product.name)}`} aria-pressed={discussionSelected} disabled={discussionDisabled && !discussionSelected} onClick={() => onDiscuss(product.product_id)}>{discussionSelected ? '已选为讨论对象' : '选为讨论对象'}</button>}
    </div>
  </article>
}
