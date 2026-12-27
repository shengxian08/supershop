import type { UiEntity, WorkflowAction } from '../api/interaction'
import type { ShipmentState } from '../api/presentation'
import { currentShipment, customerOrderStatus } from '../commerce/purchaseState'
import type { VerifiedOrders } from '../commerce/purchaseState'
import { ProductThumbnail } from '../commerce/ProductPhoto'
import { displayTime } from './RunInspector'
import { displayProductName, money } from './resultFormatting'
import { matchingQueryOrder, queryFactValue, queryOrderState, queryProductNames } from './orderQueryPresentation'
import type { OrderQueryRow, OrderQueryTableData } from './orderQueryPresentation'
import './order-query-table.css'

const shipmentLabels: Record<ShipmentState, string> = { label_created: '已创建运单', in_transit: '运输中', out_for_delivery: '派送中', delivered: '已送达', exception: '物流异常' }
function Products({ row, verifiedOrders }: { row: OrderQueryRow; verifiedOrders?: VerifiedOrders }) {
  const current = matchingQueryOrder(row, verifiedOrders)
  const products = row.summary?.item_products ?? [...new Set(current?.product_ids ?? [])].map(product_id => ({ product_id, name: '订单商品' }))
  const names = row.summary?.item_names.length ? row.summary.item_names.map(displayProductName).join('、')
    : row.detail?.items.map(item => `${displayProductName(item.product_name_snapshot)} × ${item.quantity}`).join('、') || queryProductNames(row).map(displayProductName).join('、') || '商品明细待查询'
  return <>{row.summary?.item_products?.length ? <ul className="order-query-products">{products.map((product, index) => <li key={`${product.product_id}:${index}`}>
    <ProductThumbnail product={product} className="order-query-thumbnail" /><span>{displayProductName(product.name)}</span>
  </li>)}</ul> : <div className="order-query-product-summary">{products.length > 0 && <div className="order-query-thumbnails">{products.map(product => <ProductThumbnail key={product.product_id} product={product} className="order-query-thumbnail" />)}</div>}<span>{names}</span></div>}</>
}
function factText(row: OrderQueryRow, field: string): string | null {
  const value = queryFactValue(row, field)
  return typeof value === 'string' && value ? value : null
}
function Logistics({ row, verifiedOrders }: { row: OrderQueryRow; verifiedOrders?: VerifiedOrders }) {
  const current = matchingQueryOrder(row, verifiedOrders)
  const shipment = currentShipment(current, row.tracking?.shipment ?? null)
  const status = current?.status ?? queryOrderState(row)
  if (!shipment && !row.tracking) {
    const shipmentStatus = factText(row, 'shipment.status'), description = factText(row, 'shipment.latest_event.description')
    const location = factText(row, 'shipment.latest_event.location'), occurredAt = factText(row, 'shipment.latest_event.occurred_at')
    const identifiers = [factText(row, 'shipment.carrier'), factText(row, 'shipment.tracking_number')].filter(Boolean).join(' · ')
    if (shipmentStatus && Object.hasOwn(shipmentLabels, shipmentStatus) || description || identifiers) return <div className="order-query-logistics">
      {shipmentStatus && Object.hasOwn(shipmentLabels, shipmentStatus) && <span>{shipmentLabels[shipmentStatus as ShipmentState]}</span>}
      {description && <span>{description}{location && ` · ${location}`}</span>}
      {identifiers && <small>{identifiers}</small>}
      {occurredAt && Number.isFinite(Date.parse(occurredAt)) && <time dateTime={occurredAt}>{displayTime(occurredAt)}</time>}
    </div>
  }
  if (!shipment) return <span className="order-query-muted">{!row.tracking ? '物流尚未查询'
    : status === 'paid' || status === 'processing' ? '待发货，尚无物流记录'
      : status === 'pending_payment' ? '等待付款，尚未发货'
        : status === 'shipped' ? '商家已发货，暂无物流记录'
          : status === 'delivered' ? '订单已送达，暂无物流记录' : '暂无物流记录'}</span>
  return <div className="order-query-logistics"><span>{shipmentLabels[shipment.status]}</span>
    {shipment.latest_event && <span>{shipment.latest_event.description}{shipment.latest_event.location && ` · ${shipment.latest_event.location}`}</span>}
    <small>{shipment.carrier} · {shipment.tracking_number}</small>
    {shipment.latest_event && <time dateTime={shipment.latest_event.occurred_at}>{displayTime(shipment.latest_event.occurred_at)}</time>}
    {shipment.estimated_delivery_at && <small>预计送达 {displayTime(shipment.estimated_delivery_at)}</small>}
  </div>
}
export function OrderQueryTable({ data, fill, disabled, onBusinessAction, verifiedOrders }: {
  data: OrderQueryTableData; fill: (prompt: string, selection?: UiEntity) => void; disabled: boolean
  onBusinessAction?: (action: WorkflowAction) => void; verifiedOrders?: VerifiedOrders
}) {
  return <div className="order-query-result">
    <div className="order-query-scroll" role="region" aria-label="订单与物流表格，可横向滚动" tabIndex={0}>
      <table className="order-query-table" aria-label="订单与物流查询结果"><thead><tr>
        <th scope="col">订单号</th><th scope="col">商品</th><th scope="col">金额</th><th scope="col">订单状态</th><th scope="col">物流进度</th><th scope="col">下单时间</th><th scope="col">查看</th>
      </tr></thead><tbody>{data.rows.map(row => {
        const current = matchingQueryOrder(row, verifiedOrders), status = current?.status ?? queryOrderState(row)
        const amount = row.detail?.total_amount_minor ?? row.summary?.total_amount_minor ?? queryFactValue(row, 'total_amount_minor')
        const currency = row.detail?.currency ?? row.summary?.currency ?? queryFactValue(row, 'currency')
        const createdAt = row.detail?.created_at ?? row.summary?.created_at ?? queryFactValue(row, 'created_at')
        const orderId = row.orderId ?? current?.order_id
        const navigate = () => { if (orderId) onBusinessAction?.({ kind: 'navigate', target: 'purchases', entity_id: orderId }) }
        return <tr key={`${row.orderId ?? ''}:${row.orderNo}`}><th scope="row">{row.orderNo}</th>
          <td><Products row={row} verifiedOrders={verifiedOrders} /></td>
          <td className="order-query-amount">{money(typeof amount === 'number' && Number.isSafeInteger(amount) && amount >= 0 ? amount : null, typeof currency === 'string' && /^[A-Z]{3}$/.test(currency) ? currency : null)}</td>
          <td>{status ? customerOrderStatus(current ?? { status }) : '状态待查询'}</td>
          <td><Logistics row={row} verifiedOrders={verifiedOrders} /></td>
          <td className="order-query-date">{typeof createdAt === 'string' && Number.isFinite(Date.parse(createdAt)) ? <time dateTime={createdAt}>{displayTime(createdAt)}</time> : <span className="order-query-muted">暂无记录</span>}</td>
          <td><div className="order-query-actions">{onBusinessAction && orderId ? <button type="button" className="order-query-action" disabled={disabled} onClick={navigate}>{data.intent === 'tracking' ? '查看物流' : '查看订单详情'}</button>
            : <button type="button" className="order-query-action" disabled={disabled} onClick={() => fill(data.intent === 'tracking' ? `查看订单 ${row.orderNo} 的物流与当前状态。` : `查看订单 ${row.orderNo} 的详情。`)}>{data.intent === 'tracking' ? '查看物流' : '查看订单'}</button>}</div></td>
        </tr>
      })}{!data.rows.length && <tr><td colSpan={7} className="order-query-empty">未查询到你的订单。可以提供订单号，再核对当前订单。</td></tr>}</tbody></table>
    </div>
    {data.hasMore && <p className="order-query-note">还有查询结果未展示，可以补充订单号或继续查询。</p>}
  </div>
}
