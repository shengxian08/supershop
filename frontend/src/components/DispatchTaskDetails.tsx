import type { DispatchTaskRow } from '../commerce/dispatchPresentation'
import { useMerchantOrders } from './MerchantOrderPhotos'
import { ProductThumbnail } from '../commerce/ProductPhoto'
import { displayProductName } from './resultFormatting'

export function DispatchTaskDetails({ rows }: { rows: DispatchTaskRow[] }) {
  const orders = useMerchantOrders(rows.map(row => row.orderNo))
  return <div className="dispatch-result-scroll" role="region" aria-label="待确认发货明细，可横向滚动" tabIndex={0}>
    <table className="dispatch-result-table"><caption>待确认发货明细</caption>
      <thead><tr><th scope="col">承运商</th><th scope="col">订单号</th><th scope="col">商品及数量</th><th scope="col">运单号</th><th scope="col">状态</th></tr></thead>
      <tbody>{rows.map(row => <tr key={row.orderNo}><td>{row.carrier}</td><th scope="row">{row.orderNo}</th>
        <td>{orders.get(row.orderNo)?.items?.length ? <ul className="merchant-order-products">{orders.get(row.orderNo)!.items!.map(line => <li key={line.product_id}><ProductThumbnail product={line} className="merchant-order-thumbnail" /><span>{displayProductName(line.name)} × {line.quantity}</span></li>)}</ul> : '请在发货方案中核对商品'}</td>
        <td className="dispatch-result-tracking">{row.trackingNumber}</td><td>待确认 · 尚未发货</td></tr>)}</tbody>
    </table>
  </div>
}
