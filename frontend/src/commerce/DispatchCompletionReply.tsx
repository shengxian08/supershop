import type { DispatchProposal } from './dispatchProposalApi'
import { useMerchantOrders } from '../components/MerchantOrderPhotos'
import { ProductThumbnail } from './ProductPhoto'
import { displayProductName } from '../components/resultFormatting'

/** Receipts arrive only after the batch reader validates each original proposal and fulfillment proof. */
export function DispatchCompletionReply({ receipts }: { receipts: DispatchProposal[] }) {
  const photos = useMerchantOrders(receipts.map(proposal => proposal.order.order_no))
  return <section className="dispatch-completion-reply" aria-label="批量发货结果">
    <h3>已发货 {receipts.length} 笔</h3>
    <div className="dispatch-result-scroll" role="region" aria-label="发货结果表，可横向滚动" tabIndex={0}>
      <table className="dispatch-result-table"><caption>已核验的发货结果</caption>
        <thead><tr><th scope="col">订单号</th><th scope="col">商品及数量</th><th scope="col">承运商</th><th scope="col">运单号</th><th scope="col">状态</th></tr></thead>
        <tbody>{receipts.map(proposal => {
          const candidate = photos.get(proposal.order.order_no), order = candidate?.order_id === proposal.order.order_id ? candidate : null
          return <tr key={proposal.proposal_id}>
            <th scope="row">{proposal.order.order_no}</th>
            <td><ul className="merchant-order-products">{proposal.order.items.map(line => {
              const queueImages = order?.items?.find(item => item.product_id === line.product_id)?.images
              return <li key={line.product_id}><ProductThumbnail product={{ ...line, images: queueImages?.length ? queueImages : line.images ?? [] }} className="merchant-order-thumbnail" /><span>{displayProductName(line.name)} × {line.quantity}</span></li>
            })}</ul></td>
            <td>{proposal.input.carrier}</td><td className="dispatch-result-tracking">{proposal.input.tracking_number}</td><td>已发货</td>
          </tr>
        })}</tbody>
      </table>
    </div>
  </section>
}
