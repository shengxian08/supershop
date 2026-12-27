import { AftersaleDialog } from './AftersaleDialog'
import type { PurchaseActivity } from './PurchaseProgress'
import type { PurchaseOrder } from './purchasingApi'
import { paymentConfirmed } from './purchaseState'
import './payment-progress-dialog.css'

export function PaymentProgressDialog({ activity, order: observed, readError, onClose, onViewOrder, onRefresh, onResume, onAssistant }: {
  activity: PurchaseActivity; order: PurchaseOrder | null; readError: string; onClose: () => void
  onViewOrder?: (orderId: string) => void; onRefresh?: () => void; onResume?: () => void; onAssistant?: () => void
}) {
  const order = observed?.order_id === activity.orderId ? observed : null
  const cancelled = !!order?.cancellation_requested || !!order?.aftersale?.cancelled_before_dispatch
  const aftersale = !!order?.aftersale && !['rejected', 'withdrawn'].includes(order.aftersale.status)
  const success = activity.phase === 'created' && !!order && !readError && !cancelled && !aftersale && paymentConfirmed(order.status)
  let title = '正在创建订单'
  let detail = '正在核对商品与数量，请勿重复提交。'
  let waiting = true
  if (activity.phase === 'created') {
    if (readError) { title = '付款状态待核实'; detail = '暂时无法读取最新订单，请核对原订单，不要重复购买。'; waiting = false }
    else if (!order) { title = '正在读取本次订单'; detail = '订单已创建，付款结果以服务器核实为准。' }
    else if (cancelled && ['pending_payment', 'paid', 'processing'].includes(order.status)) { title = '订单取消核实中'; detail = '服务器正在核实取消与支付结果，请以订单当前状态为准。' }
    else if (aftersale && paymentConfirmed(order.status)) { title = '订单售后处理中'; detail = '请以本次订单中的当前状态和售后记录为准。'; waiting = false }
    else if (order.status === 'pending_payment') { title = '正在付款'; detail = '演示订单正在进行模拟付款，请等待服务器确认。' }
    else {
      waiting = false
      title = success ? '付款成功' : order.status === 'cancelled' ? '订单已取消' : order.status === 'refunded' ? '订单已退款' : '订单售后处理中'
      detail = success ? '购买成功，可查看本次订单和配送信息。' : '请以本次订单中的当前状态为准。'
    }
  } else if (activity.phase === 'checking') { title = '正在核对原购买结果'; detail = '正在确认是否已创建订单，请勿重新下单。' }
  else if (activity.phase === 'unknown') { title = '购买结果待确认'; detail = '请继续核对原请求，避免重复购买。'; waiting = false }
  else if (activity.phase === 'failed' || activity.phase === 'needs_input') {
    title = activity.phase === 'failed' ? '购买未完成' : '需要补充购买信息'
    detail = '请返回对话查看原因并补充信息。'; waiting = false
  }
  return <AftersaleDialog open busy={false} heading="本次付款" onClose={onClose}>
    <div className="payment-feedback" aria-live="polite" aria-busy={waiting}>
      {success ? <svg className="payment-success-icon" viewBox="0 0 64 64" role="img" aria-label="付款成功"><circle cx="32" cy="32" r="30" /><path d="m18 32 9 9 19-20" /></svg>
        : <span className={waiting ? 'payment-wait-icon' : 'payment-neutral-icon'} aria-hidden="true">{waiting ? '' : '!'}</span>}
      <h3>{title}</h3><p>{detail}</p>
      {order && <p className="payment-order-number">订单号 {order.order_no}</p>}
      <div className="payment-feedback-actions">
        {activity.phase === 'unknown' && onResume && <button type="button" onClick={onResume}>继续核对原购买结果</button>}
        {activity.phase === 'created' && readError && onRefresh && <button type="button" onClick={onRefresh}>重新读取付款状态</button>}
        {['failed', 'needs_input'].includes(activity.phase) && onAssistant && <button type="button" onClick={onAssistant}>返回对话补充信息</button>}
        {order && onViewOrder && <button type="button" onClick={() => onViewOrder(order.order_id)}>查看本次订单</button>}
        <button type="button" className="subtle" onClick={onClose}>关闭</button>
      </div>
    </div>
  </AftersaleDialog>
}
