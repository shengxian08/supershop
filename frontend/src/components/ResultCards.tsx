import type { Presentation, Product, ResultBlock, ShipmentState } from '../api/presentation'
import type { UiEntity, WorkflowAction } from '../api/interaction'
import { displayTime } from './RunInspector'
import { Icon } from './Icon'
import { CustomerOrdersCard, ProductAvailability, ProductBuyButton, ProductComparisonCard, ProductSpecifications, PurchaseQuoteCard } from './CustomerTaskCards'
import { TaskOutcomeCard } from './TaskOutcomeCard'
import type { CatalogRunCompletion } from '../commerce/catalogCompletion'
import type { DispatchProposal } from '../commerce/dispatchProposalApi'
import { ProductThumbnail } from '../commerce/ProductPhoto'
import { displayProductName, isVisibleResultBlock, money } from './resultFormatting'
import type { PurchaseOrder } from '../commerce/purchasingApi'
import { currentShipment, verifiedOrderNumber, customerOrderStatus } from '../commerce/purchaseState'
import type { VerifiedOrders } from '../commerce/purchaseState'
import { OrderQueryTable } from './OrderQueryTable'
import { getOrderQueryTable } from './orderQueryPresentation'
import './customer-task-cards.css'
export { money } from './resultFormatting'

const shipmentLabels: Record<ShipmentState, string> = { label_created: '已创建运单', in_transit: '运输中', out_for_delivery: '派送中', delivered: '已送达', exception: '物流异常' }
type Action = { fill: (prompt: string, selection?: UiEntity) => void; disabled: boolean; onBuy?: (product: Product) => void; onBusinessAction?: (action: WorkflowAction) => void; livePurchaseStatuses?: Readonly<Record<string, PurchaseOrder['status']>>; verifiedOrders?: VerifiedOrders; purchaseOrderLinks?: Readonly<Record<string, string>>; onOpenPurchaseOrder?: (orderId: string) => void; catalogCompletion?: CatalogRunCompletion | null; dispatchCompletion?: DispatchProposal[] | null }
function ProductRow({ product, ordinal, fill, disabled, onBuy, onBusinessAction, verifiedOrders }: Action & { product: Product; ordinal?: number }) {
  return <div className="product-row">
    <ProductThumbnail product={product} />
    <div className="product-info"><h4>{ordinal !== undefined ? `${ordinal}. ` : ''}{displayProductName(product.name)}</h4><span className="result-muted">{product.sku}</span>
      <span className="price-label">当前售价 <strong>{money(product.price_minor, product.currency)}</strong></span>
      <div className="product-actions"><ProductBuyButton product={product} disabled={disabled} onBuy={onBuy} verifiedOrders={verifiedOrders} />
        <button className="card-action" disabled={disabled} onClick={() => onBusinessAction ? onBusinessAction({ kind: 'navigate', target: 'shop', entity_id: product.product_id }) : fill(`查看商品「${displayProductName(product.name)}」的详情。`, { kind: 'product', id: product.product_id, label: displayProductName(product.name) })}>查看商品详情</button>
      </div></div>
  </div>
}
function Card({ block, fill, disabled, onBuy, onBusinessAction, livePurchaseStatuses, verifiedOrders, purchaseOrderLinks, onOpenPurchaseOrder, catalogCompletion, dispatchCompletion }: Action & { block: ResultBlock }) {
  switch (block.kind) {
    case 'agent_task': return <TaskOutcomeCard data={block.data} catalogCompletion={catalogCompletion} dispatchCompletion={dispatchCompletion} />
    case 'product_comparison': return <ProductComparisonCard data={block.data} fill={fill} disabled={disabled} onBuy={onBuy} onBusinessAction={onBusinessAction} verifiedOrders={verifiedOrders} />
    case 'purchase_quote': return <PurchaseQuoteCard data={block.data} fill={fill} disabled={disabled} onBusinessAction={onBusinessAction} />
    case 'customer_orders': return <CustomerOrdersCard data={block.data} fill={fill} disabled={disabled} onBusinessAction={onBusinessAction} verifiedOrders={verifiedOrders} />
    case 'portfolio_purchase': return <section className="result-card" data-result-kind={block.kind} aria-label="模拟购买结果">
      <div className="result-heading"><h3><Icon name="order" />模拟购买订单</h3><span className="state-pill">{customerOrderStatus(verifiedOrders?.[block.data.order_id] ?? { status: livePurchaseStatuses?.[block.data.order_id] ?? block.data.status })}</span></div>
      <div className="detail-summary"><h4>{block.data.order_no}</h4><strong>{money(block.data.total_amount_minor, block.data.currency)}</strong></div>
      {onBusinessAction && <button type="button" className="card-action" disabled={disabled} onClick={() => onBusinessAction({ kind: 'navigate', target: 'purchases', entity_id: block.data.order_id })}>查看订单详情</button>}
      <p className="card-note">数量 {block.data.quantity} 件。模拟付款由系统自动处理，付款结果以服务器确认的订单状态为准。</p>
    </section>
    case 'cart': return <section className="result-card" data-result-kind="cart" aria-label="购物车查询结果">
      <div className="result-heading"><h3><Icon name="order" />查询时的购物车</h3><span className="result-muted">全车 {block.data.item_count} 种商品</span></div>
      <p className="card-note">这是查询时的快照。价格为当前估算，结算时重新核对商品、价格及库存；查询不会预留库存或下单。</p>
      {onBusinessAction && <button type="button" className="card-action" disabled={disabled} onClick={() => onBusinessAction({ kind: 'navigate', target: 'purchases' })}>前往购物车核对</button>}
      {block.data.item_count > 0 && <div className="detail-summary"><h4>全车估算合计</h4><strong>{money(block.data.total_amount_minor, block.data.currency)}</strong></div>}
      {block.data.item_count > 0 && (block.data.currency === null || block.data.total_amount_minor === null) && <p className="card-note">币种不同或金额超出范围，当前无法合计，请在商城购物车核对。</p>}
      <ul className="order-items cart-result-items">{block.data.items.map(item => <li key={item.product_id}>
        <ProductThumbnail product={item} />
        <div className="product-info"><strong>{displayProductName(item.name)}</strong><span className="result-muted">{item.sku} · 数量 {item.quantity}</span>
          <span className="price-label">当前单价 <strong>{money(item.unit_price_minor, item.currency)}</strong></span>
          <span className="result-muted">小计 {money(item.line_total_minor, item.currency)}</span>
          <span className={`state-pill ${!item.purchasable || item.available_quantity < item.quantity ? 'state-warning' : ''}`}>{!item.purchasable ? '当前不可购买' : item.available_quantity < item.quantity ? `库存不足，当前可用 ${item.available_quantity} 件` : `当前可用 ${item.available_quantity} 件`}</span>
        </div>
        <button className="card-action" disabled={disabled} onClick={() => fill(`查看商品「${displayProductName(item.name)}」的详情。`, { kind: 'product', id: item.product_id, label: displayProductName(item.name) })}>查看商品详情</button>
      </li>)}</ul>
      {!block.data.items.length && <p className="card-empty">{block.data.item_count === 0 ? '购物车还是空的，可以先去商城挑选商品。' : '当前页没有商品，请重新查询购物车。'}</p>}
      <div className="card-footer"><button className="card-action" disabled={disabled} onClick={() => fill('查询我的购物车。')}>重新查询购物车</button>
        {block.data.has_more && block.data.next_offset !== null && <button className="card-action" disabled={disabled} onClick={() => fill(`查询我的购物车，从第 ${block.data.next_offset! + 1} 种商品开始，最多 10 种。`)}>查询下一页购物车</button>}
      </div>
    </section>
    case 'product_search': return <section className="result-card" data-result-kind={block.kind} aria-label={block.data.display_mode === 'recommendation' ? '为你推荐' : '商品搜索结果'}>
      <div className="result-heading"><h3><Icon name="search" />{block.data.display_mode === 'recommendation' ? '为你推荐' : '商品搜索'}</h3><span className="result-muted">{block.data.items.length} 件商品</span></div>
      {block.data.items.length ? block.data.items.map((product, index) => <ProductRow key={`${product.product_id}:${index}`} product={product} ordinal={block.data.display_mode === 'recommendation' ? index + 1 : undefined} fill={fill} disabled={disabled} onBuy={onBuy} onBusinessAction={onBusinessAction} verifiedOrders={verifiedOrders} />) : <p className="card-empty">没有找到匹配商品，可以换个关键词再试。</p>}
      {block.data.has_more && <p className="card-note">仅展示部分商品，请细化搜索关键词。</p>}
    </section>
    case 'product_detail': {
      const linkedId = purchaseOrderLinks?.[block.data.product_id]
      const orderId = linkedId && verifiedOrders?.[linkedId]?.product_ids.includes(block.data.product_id) ? linkedId : undefined
      return <section className="result-card" data-result-kind={block.kind} aria-label="商品详情结果">
      <div className="result-heading"><h3><Icon name="product" />商品详情</h3><span className="result-muted">{block.data.sku}</span></div>
      <div className="product-detail-overview"><ProductThumbnail product={block.data} className="product-detail-photo" /><div className="product-info"><div className="detail-summary"><h4>{displayProductName(block.data.name)}</h4><span className="price-label">当前售价 <strong>{money(block.data.price_minor, block.data.currency)}</strong></span></div></div></div>
      <p className="product-description">{block.data.description}</p>
      <ProductAvailability product={block.data} />
      <ProductSpecifications product={block.data} />
      {orderId && onOpenPurchaseOrder ? <button type="button" className="card-action" disabled={disabled} onClick={() => onOpenPurchaseOrder(orderId)}>查看本次订单</button> : onBusinessAction && <button type="button" className="card-action" disabled={disabled} onClick={() => onBusinessAction({ kind: 'navigate', target: 'shop', entity_id: block.data.product_id })}>查看最新商品详情</button>}
      {onBuy && <div className="product-actions"><ProductBuyButton product={block.data} disabled={disabled} onBuy={onBuy} verifiedOrders={verifiedOrders} /></div>}
    </section>
    }
    case 'order_detail': return <section className="result-card" data-result-kind={block.kind} aria-label="订单详情结果">
      <div className="result-heading"><h3><Icon name="order" />订单详情</h3><span className="state-pill">{customerOrderStatus(verifiedOrderNumber(block.data.order_no, verifiedOrders) ?? block.data)}</span></div>
      <div className="detail-summary"><h4>{block.data.order_no}</h4><span className="price-label">成交总额 <strong>{money(block.data.total_amount_minor, block.data.currency)}</strong></span></div>
      <p className="result-muted">下单时间 {displayTime(block.data.created_at)}</p>
      {onBusinessAction && <button type="button" className="card-action" disabled={disabled} onClick={() => onBusinessAction({ kind: 'navigate', target: 'purchases' })}>前往我的订单</button>}
      <ul className="order-items">{block.data.items.map((item, index) => <li key={`${item.line_no}:${index}`}>
        <div><strong>{displayProductName(item.product_name_snapshot)}</strong><span className="result-muted">{item.sku_snapshot} · 数量 {item.quantity}</span></div>
        <span className="historical-price">下单单价<strong>{money(item.unit_price_minor, block.data.currency)}</strong></span>
      </li>)}</ul>
      {!block.data.items.length && <p className="card-empty">暂无商品明细。</p>}
      {block.data.items_has_more && <p className="card-note">订单商品较多，当前展示部分明细。</p>}
      <div className="card-footer"><button className="card-action" disabled={disabled} onClick={() => fill(`查看订单 ${block.data.order_no} 的物流。`)}>查询物流<Icon name="truck" /></button></div>
    </section>
    case 'order_status': {
      const { order_no } = block.data
      const current = verifiedOrderNumber(order_no, verifiedOrders)
      const shipment = currentShipment(current, block.data.shipment)
      const status = current?.status ?? block.data.status
      const awaitingShipment = !shipment && (status === 'paid' || status === 'processing')
      return <section className="result-card" data-result-kind={block.kind} aria-label="物流查询结果">
        <div className="result-heading"><h3><Icon name="truck" />物流状态</h3><span className={`state-pill ${shipment?.status === 'exception' ? 'state-warning' : ''}`}>{customerOrderStatus(current ?? { status })}</span></div>
        <p className="result-muted">订单 {order_no}</p>
        {onBusinessAction && <button type="button" className="card-action" disabled={disabled} onClick={() => onBusinessAction({ kind: 'navigate', target: 'purchases', ...(current ? { entity_id: current.order_id } : {}) })}>前往我的订单</button>}
        {shipment ? <><p className="result-muted">物流进度：<span>{shipmentLabels[shipment.status]}</span></p><div className="tracking-summary"><strong>{shipment.carrier}</strong><span>运单号 {shipment.tracking_number}</span></div>
          {shipment.latest_event ? <div className="shipment-event"><span className="event-dot" /><div><strong>{shipment.latest_event.description}</strong><p className="result-muted">{shipment.latest_event.location && `${shipment.latest_event.location} · `}{displayTime(shipment.latest_event.occurred_at)}</p></div></div> : <p className="card-empty">暂无物流事件。</p>}
          {shipment.estimated_delivery_at && <p className="card-note">预计送达 {displayTime(shipment.estimated_delivery_at)}</p>}
        </> : <p className="card-empty">{awaitingShipment ? '付款已确认，等待商家发货。' : status === 'pending_payment' ? '等待付款，尚未发货。' : status === 'shipped' ? '商家已发货，可查看订单详情核对物流。' : status === 'delivered' ? '订单已送达。' : '暂无物流记录。'}</p>}
      </section>
    }
  }
}
export function ResultCards({ presentation, fill, disabled, onBuy, onBusinessAction, livePurchaseStatuses, verifiedOrders, purchaseOrderLinks, onOpenPurchaseOrder, catalogCompletion, dispatchCompletion, compactOrders = true }: Action & { presentation?: Presentation | null; compactOrders?: boolean }) {
  if (!presentation) return null
  const orderQuery = compactOrders ? getOrderQueryTable(presentation) : null
  if (orderQuery) return <OrderQueryTable data={orderQuery} fill={fill} disabled={disabled} onBusinessAction={onBusinessAction} verifiedOrders={verifiedOrders} />
  const visibleBlocks = presentation.blocks.filter(isVisibleResultBlock)
  if (!visibleBlocks.length) return null
  return <div className="result-cards">{visibleBlocks.map((block, index) => <Card key={index} block={block} fill={fill} disabled={disabled} onBuy={onBuy} onBusinessAction={onBusinessAction} livePurchaseStatuses={livePurchaseStatuses} verifiedOrders={verifiedOrders} purchaseOrderLinks={purchaseOrderLinks} onOpenPurchaseOrder={onOpenPurchaseOrder} catalogCompletion={catalogCompletion} dispatchCompletion={dispatchCompletion} />)}
    {presentation.truncated && <p className="card-note">查询结果较多，部分结果未展示。可以针对商品或订单继续提问。</p>}
  </div>
}
