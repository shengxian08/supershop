import { money } from '../components/ResultCards'
import { displayProductName } from '../components/resultFormatting'
import type { PurchaseLine } from './purchasingApi'
import { ProductThumbnail } from './ProductPhoto'
import './order-product-line.css'

export function OrderProductLine({ line }: { line: PurchaseLine }) {
  return <div className="order-line order-product-line">
    <ProductThumbnail product={line} />
    <span>{displayProductName(line.name)} × {line.quantity}</span>
    <strong>{money(line.line_total_minor, line.currency)}</strong>
  </div>
}
