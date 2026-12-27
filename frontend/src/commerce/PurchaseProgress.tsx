import type { PurchaseOrder } from './purchasingApi'

export interface PurchaseActivity {
  requestId: string
  phase: 'buying' | 'checking' | 'unknown' | 'failed' | 'needs_input' | 'created'
  orderId?: string
  detail?: string
  restored?: boolean
}

export function PurchaseProgress({ activity, order: observed, readError, onResume, onAssistant, onRefresh, onViewOrder }: {
  activity: PurchaseActivity; order: PurchaseOrder | null; readError: string
  onResume?: () => void; onAssistant?: () => void; onRefresh?: () => void; onViewOrder?: () => void
}) {
  const order = observed?.order_id === activity.orderId ? observed : null
  const cancelled = !!order?.cancellation_requested || !!order?.aftersale?.cancelled_before_dispatch
  const aftersale = !!order?.aftersale && !['rejected', 'withdrawn'].includes(order.aftersale.status)
  let title = '正在购买中'
  let detail = '正在核对商品并创建订单，请勿重复购买。'
  let waiting = true
  if (activity.phase === 'checking') {
    title = '正在核对购买结果'; detail = '正在查询原请求是否已创建订单，请稍候。'
  } else if (activity.phase === 'unknown') {
    title = '购买结果待确认'; detail = '暂时无法确认结果。请继续核对原请求，避免重复下单。'; waiting = false
  } else if (activity.phase === 'failed' || activity.phase === 'needs_input') {
    title = activity.phase === 'failed' ? '购买未完成' : '需要补充购买信息'
    detail = '请返回助手查看原因，核对后再继续。'; waiting = false
  } else if (activity.phase === 'created') {
    if (!order) {
      title = readError ? '订单已创建，详情暂未读取' : '订单已创建'
      detail = readError || '正在读取本次订单，付款状态以服务器确认为准。'
      waiting = !readError
    } else if (readError) {
      title = '订单状态待核实'; detail = `暂时无法读取最新状态：${readError}`; waiting = false
    } else if (cancelled && ['pending_payment', 'paid', 'processing'].includes(order.status)) {
      title = '订单取消核实中'
      detail = '服务器正在核实取消与支付结果，请以订单当前状态为准。'
    } else if (aftersale && ['paid', 'processing', 'shipped', 'delivered'].includes(order.status)) {
      title = '订单售后处理中'
      detail = '请以本次订单中的当前状态和售后记录为准。'; waiting = false
    } else if (order.status === 'pending_payment') {
      title = '订单已创建，正在确认付款'
      detail = '演示订单正在使用模拟支付，请等待服务器确认。'
    } else {
      waiting = false
      const paid = !cancelled && !aftersale && ['paid', 'processing', 'shipped', 'delivered'].includes(order.status)
      title = paid ? '购买成功' : order.status === 'cancelled' ? '订单已取消' : order.status === 'refunded' ? '订单已退款' : '订单退款处理中'
      detail = paid ? '服务器已确认付款成功，可查看本次订单和配送信息。' : '以订单详情中的最新状态为准。'
    }
  }
  return <section className={`purchase-progress${waiting ? ' is-waiting' : ''}`} aria-label="本次购买进度" aria-live="polite">
    <div className="purchase-progress-heading"><span className="purchase-progress-indicator" aria-hidden="true" /><h2>{title}</h2></div>
    <p>{detail}</p>
    {order && <p className="muted">订单号：{order.order_no}</p>}
    <div className="editor-actions">
      {activity.phase === 'unknown' && onResume && <button type="button" onClick={onResume}>继续核对购买结果</button>}
      {activity.phase === 'created' && readError && onRefresh && <button type="button" onClick={onRefresh}>重新读取本次订单</button>}
      {activity.orderId && onViewOrder && <button type="button" onClick={onViewOrder}>查看本次订单</button>}
      {onAssistant && <button type="button" className="subtle" onClick={onAssistant}>查看助手记录</button>}
    </div>
  </section>
}
