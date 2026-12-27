import type { CustomerOrders, Product, ProductComparison, PurchaseQuote } from '../api/presentation'
import type { UiEntity, WorkflowAction } from '../api/interaction'
import { Icon } from './Icon'
import { displayTime } from './RunInspector'
import { displayProductName, money } from './resultFormatting'
import { ProductThumbnail } from '../commerce/ProductPhoto'
import { purchasedProduct, customerOrderStatus } from '../commerce/purchaseState'
import type { VerifiedOrders } from '../commerce/purchaseState'
import { ProductSpecifications } from './ProductSpecifications'
export { ProductSpecifications } from './ProductSpecifications'

type Action = { fill: (prompt: string, selection?: UiEntity) => void; disabled: boolean; onBusinessAction?: (action: WorkflowAction) => void }

export function ProductAvailability({ product }: { product: Product }) {
  return <p className="result-muted product-availability">{product.available == null ? '库存待确认' : product.available === 0 ? '查询时暂无库存' : `查询时可用 ${product.available} 件`}</p>
}

export function ProductBuyButton({ product, disabled, onBuy, verifiedOrders }: { product: Product; disabled: boolean; onBuy?: (product: Product) => void; verifiedOrders?: VerifiedOrders }) {
  if (!onBuy) return null
  const purchased = purchasedProduct(product.product_id, verifiedOrders)
  if (purchased === 'paid') return <span className="product-purchase-success"><svg viewBox="0 0 20 20" aria-hidden="true"><path d="m3 10 5 5 9-10" /></svg>购买成功</span>
  const soldOut = product.available === 0
  return <button type="button" className="card-action product-buy-action" disabled={disabled || soldOut || purchased === 'pending'}
    title={soldOut ? '当前暂无库存' : `购买 1 件${displayProductName(product.name)}`}
    onClick={() => onBuy(product)}>{purchased === 'pending' ? '正在付款中' : '一键购买'}</button>
}

export function ProductComparisonCard({ data, fill, disabled, onBuy, onBusinessAction, verifiedOrders }: Action & { data: ProductComparison; onBuy?: (product: Product) => void; verifiedOrders?: VerifiedOrders }) {
  return <section className="result-card" data-result-kind="product_comparison" aria-label="商品比较结果">
    <div className="result-heading"><h3><Icon name="product" />商品比较</h3><span className="result-muted">{data.items.length} 款候选</span></div>
    <div className="comparison-products">{data.items.map((product, index) => <article className="comparison-product" key={`${product.product_id}:${index}`} aria-label={`候选 ${index + 1}：${displayProductName(product.name)}`}>
      <ProductThumbnail product={product} className="comparison-product-photo" />
      <div className="comparison-product-heading"><span className="comparison-index">{index + 1}</span><h4>{displayProductName(product.name)}</h4></div>
      <span className="price-label">当前售价 <strong>{money(product.price_minor, product.currency)}</strong></span>
      <ProductAvailability product={product} />
      <ProductSpecifications product={product} />
      <div className="comparison-actions"><button className="card-action" disabled={disabled} onClick={() => onBusinessAction ? onBusinessAction({ kind: 'navigate', target: 'shop', entity_id: product.product_id }) : fill(`查看商品「${displayProductName(product.name)}」的详情。`, { kind: 'product', id: product.product_id, label: displayProductName(product.name) })}>查看详情</button>
        <button className="card-action choose-product" disabled={disabled} onClick={() => fill(`我选商品「${displayProductName(product.name)}」，请按当前条件继续，先核对价格和库存。`, { kind: 'product', id: product.product_id, label: displayProductName(product.name) })}>选这款</button>
        <ProductBuyButton product={product} disabled={disabled} onBuy={onBuy} verifiedOrders={verifiedOrders} /></div>
    </article>)}</div>
    {!data.items.length && <p className="card-empty">没有找到可比较的商品，请调整条件后再查询。</p>}
    {data.has_more && <p className="card-note">仅展示部分候选，可补充预算、佩戴方式等条件继续筛选。</p>}
    <p className="card-note">查询时间 {displayTime(data.observed_at)}。未知规格需进一步确认，价格和库存以再次查询为准。</p>
  </section>
}

export function PurchaseQuoteCard({ data, fill, disabled, onBusinessAction }: Action & { data: PurchaseQuote }) {
  return <section className="result-card" data-result-kind="purchase_quote" aria-label="购买方案报价">
    <div className="result-heading"><h3><Icon name="order" />购买方案报价</h3><span className={`state-pill ${data.stock_sufficient ? '' : 'state-warning'}`}>{data.stock_sufficient ? '查询时库存足够' : '库存不足'}</span></div>
    <ul className="order-items quote-items">{data.lines.map((line, index) => <li key={`${line.product.product_id}:${index}`}>
      <ProductThumbnail product={line.product} /><div className="product-info"><strong>{displayProductName(line.product.name)}</strong><span className="result-muted">数量 {line.quantity} · 单价 {money(line.product.price_minor, line.product.currency)}</span>
        <span className="result-muted">商品行小计 {money(line.subtotal_minor, data.currency)}</span>
        {!line.stock_sufficient && <span className="state-pill state-warning">库存不足{line.product.available != null ? `，当前可用 ${line.product.available} 件` : '，请再次核对'}</span>}
      </div>
      <button className="card-action" disabled={disabled} onClick={() => onBusinessAction ? onBusinessAction({ kind: 'navigate', target: 'shop', entity_id: line.product.product_id }) : fill(`查看商品「${displayProductName(line.product.name)}」的详情。`, { kind: 'product', id: line.product.product_id, label: displayProductName(line.product.name) })}>查看商品详情</button>
    </li>)}</ul>
    <dl className="quote-totals"><div className="quote-subtotal"><dt>商品小计</dt><dd>{money(data.subtotal_minor, data.currency)}</dd></div>
      <div><dt>运费</dt><dd>待结算时确认</dd></div><div><dt>优惠</dt><dd>待结算时确认</dd></div><div><dt>应付总额</dt><dd>待结算时确认</dd></div></dl>
    <p className="card-note">这是查询时的商品报价，尚未预留库存。确认前重新核对价格和库存，运费及优惠待结算时确认。</p>
    <p className="result-muted">查询时间 {displayTime(data.observed_at)}</p>
  </section>
}

export function CustomerOrdersCard({ data, fill, disabled, onBusinessAction, verifiedOrders }: Action & { data: CustomerOrders; verifiedOrders?: VerifiedOrders }) {
  const intent = data.intent ?? 'order_lookup'
  return <section className="result-card" data-result-kind="customer_orders" aria-label="我的订单选择">
    <div className="result-heading"><h3><Icon name="order" />{intent === 'aftersale_request' ? '选择你的订单' : intent === 'tracking' ? '订单与物流' : '我的订单'}</h3><span className="result-muted">{data.items.length} 笔订单</span></div>
    {intent === 'aftersale_request' && <p className="card-note">选择订单后会重新读取当前状态和适用政策，申请提交不表示退款到账。</p>}
    <ul className="customer-order-options">{data.items.map(order => {
      const verified = verifiedOrders?.[order.order_id]
      const productIds = verified?.order_id === order.order_id && verified.order_no === order.order_no ? verified.product_ids : []
      const products = order.item_products ?? [...new Set(productIds)].map(product_id => ({ product_id, name: '订单商品' }))
      const status = verifiedOrders?.[order.order_id]?.status ?? order.status
      const refundState = status === 'refunded' || status === 'refund_pending'
      const readOnly = refundState || status === 'cancelled' || status === 'pending_payment'
      const actionLabel = intent === 'tracking' ? '查看物流' : intent === 'order_lookup' ? '查看订单' : status === 'refunded' ? '查看退款记录' : status === 'refund_pending' ? '查看售后进度' : readOnly ? '查看订单' : '选择订单'
      return <li key={order.order_id}>
        <div className="customer-order-heading"><h4>{order.order_no}</h4><span className="state-pill">{customerOrderStatus(verifiedOrders?.[order.order_id] ?? { status })}</span></div>
        {order.item_products?.length ? <ul className="customer-order-products">{products.map((product, index) => <li key={`${product.product_id}:${index}`}>
          <ProductThumbnail product={product} /><span>{displayProductName(product.name)}</span>
        </li>)}</ul> : <>
          {products.length > 0 && <div className="customer-order-thumbnails">{products.map(product => <ProductThumbnail key={product.product_id} product={product} />)}</div>}
          <p className="customer-order-items">{order.item_names.length ? order.item_names.map(displayProductName).join('、') : '商品明细待查询'}</p>
        </>}
        <div className="customer-order-meta"><span>{money(order.total_amount_minor, order.currency)}</span><span className="result-muted">下单时间 {displayTime(order.created_at)}</span></div>
        <div className="card-footer">{onBusinessAction && <button type="button" className="card-action" disabled={disabled} onClick={() => onBusinessAction({ kind: 'navigate', target: 'purchases', entity_id: order.order_id })}>查看订单详情</button>}<button className="card-action" disabled={disabled} onClick={() => onBusinessAction && (intent === 'tracking' || intent === 'order_lookup' || refundState || readOnly) ? onBusinessAction({ kind: 'navigate', target: 'purchases', entity_id: order.order_id }) : fill(intent === 'tracking' ? `查看订单 ${order.order_no} 的物流与当前状态。`
          : intent === 'order_lookup' ? `查看订单 ${order.order_no} 的详情。` : refundState
          ? `查看订单 ${order.order_no} 的当前售后与退款状态。`
          : readOnly ? `查看订单 ${order.order_no} 的详情。` : `选择订单 ${order.order_no} 办理售后，请查询当前订单状态和适用政策。`)}>{actionLabel}</button></div>
      </li>
    })}</ul>
    {!data.items.length && <p className="card-empty">未查询到你的订单。可以提供订单号，再核对当前订单。</p>}
    {data.has_more && <p className="card-note">还有订单未展示，可以提供订单号继续查询。</p>}
    <p className="result-muted">查询时间 {displayTime(data.observed_at)}</p>
  </section>
}
