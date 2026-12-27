import { useEffect, useRef, useState } from 'react'
import type { CheckoutAttempt, PurchaseWorkspace } from './Purchasing'
import type { PurchaseOrder } from './purchasingApi'
import { purchaseFailure } from './purchasingApi'
import { paymentConfirmed } from './purchaseState'
import { CommerceError } from './api'
import type { PaymentApi, PaymentView } from './paymentApi'

export function CheckoutPaymentFeedback({ attempt, readOrder, payments, error, busy, onRetry, onClose, onComplete }: {
  attempt: CheckoutAttempt; readOrder: PurchaseWorkspace['readOrderDetails']; error: string; busy: boolean
  payments?: Pick<PaymentApi, 'get'>; onRetry: () => void; onClose: () => void; onComplete: (orderId: string) => void
}) {
  const [observed, setObserved] = useState<PurchaseOrder | null>(null)
  const [readError, setReadError] = useState(''), [revision, setRevision] = useState(0)
  const [payment, setPayment] = useState<PaymentView | null>(null), [paymentMissing, setPaymentMissing] = useState(false)
  const [visible, setVisible] = useState(() => document.visibilityState !== 'hidden')
  const element = useRef<HTMLDivElement>(null), callbacks = useRef({ onComplete })
  useEffect(() => { callbacks.current = { onComplete } }, [onComplete])
  useEffect(() => {
    const change = () => setVisible(document.visibilityState !== 'hidden')
    document.addEventListener('visibilitychange', change)
    return () => document.removeEventListener('visibilitychange', change)
  }, [])
  const orderId = attempt.phase === 'created' ? attempt.orderId : undefined
  useEffect(() => {
    if (!orderId || !visible) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    setObserved(null); setReadError(''); setPayment(null); setPaymentMissing(false)
    async function poll() {
      try {
        // The checkout receipt may be a historical replay. Only a fresh matching
        // order read can confirm this attempt's payment result.
        const order = await readOrder(orderId!, controller.signal)
        if (controller.signal.aborted) return
        if (order.order_id !== orderId) throw new Error('Order identity mismatch')
        let currentPayment: PaymentView | null = null, missing = false
        if (order.status === 'pending_payment' && payments) {
          try {
            currentPayment = await payments.get(orderId!, controller.signal)
            if (currentPayment.order_id !== orderId || currentPayment.amount_minor !== order.total_amount_minor || currentPayment.currency !== order.currency
              || Date.parse(currentPayment.expires_at) > Date.parse(order.expires_at)) throw new Error('Payment identity mismatch')
          } catch (cause) {
            if (cause instanceof CommerceError && cause.status === 404 && cause.code === 'PAYMENT_NOT_FOUND') missing = true
            else throw cause
          }
        }
        if (controller.signal.aborted) return
        setPayment(currentPayment); setPaymentMissing(missing)
        setObserved(order); setReadError('')
        if (order.status === 'pending_payment' && !missing && !['review', 'expired'].includes(currentPayment?.state ?? '')) timer = setTimeout(() => void poll(), 1000)
      } catch (cause) {
        if (!controller.signal.aborted) { setObserved(null); setReadError(purchaseFailure(cause)) }
      }
    }
    void poll()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [orderId, readOrder, payments, revision, visible])
  const order = observed?.order_id === orderId ? observed : null
  const cancelled = !!order?.cancellation_requested || !!order?.aftersale?.cancelled_before_dispatch
  const aftersale = !!order?.aftersale && !['rejected', 'withdrawn'].includes(order.aftersale.status)
  const success = attempt.phase === 'created' && !!order && !readError && !cancelled && !aftersale && paymentConfirmed(order.status)
  useEffect(() => {
    if (!success || !orderId || !visible) return
    let superseded = false
    const ownDialog = element.current?.closest('dialog')
    const check = () => {
      if ([...document.querySelectorAll('dialog[open], [role="dialog"][aria-modal="true"]')].some(dialog => dialog !== ownDialog)) superseded = true
    }
    const watch = new MutationObserver(check)
    watch.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['open', 'aria-modal'] })
    check()
    const timer = setTimeout(() => {
      if (!superseded && ownDialog?.open) callbacks.current.onComplete(orderId)
    }, 1500)
    return () => { clearTimeout(timer); watch.disconnect() }
  }, [success, orderId, visible])
  let title = '正在提交订单', detail = '正在核对本次订单，请勿重复提交。', waiting = true
  if (attempt.phase === 'unknown') {
    title = '提交结果待确认'; detail = '已保留原始结算请求，请重试核对，避免重复下单。'; waiting = false
  } else if (attempt.phase === 'created') {
    if (readError) {
      title = '支付状态待核实'; detail = '暂时无法读取本次订单的最新状态，请核对原订单，勿重复下单。'; waiting = false
    } else if (!order) {
      title = '正在读取支付状态'; detail = '订单已创建，正在等待服务器核实本次模拟付款结果。'
    } else if (order.status === 'pending_payment' && payment?.state === 'review') {
      title = '支付结果需要核实'; detail = '服务器正在核实本次付款，请查看订单或联系商家，避免重复发起。'; waiting = false
    } else if (order.status === 'pending_payment' && payment?.state === 'expired') {
      title = '付款已关闭，订单状态待核实'; detail = '请重新读取本次订单，以服务器核实的订单与库存状态为准。'; waiting = false
    } else if (order.status === 'pending_payment' && paymentMissing) {
      title = '模拟付款尚未开始'; detail = '本次订单暂未找到付款记录，请查看本次订单并核对原记录后继续。'; waiting = false
    } else if (order.status === 'pending_payment') {
      title = cancelled || payment?.cancel_requested ? '订单取消核实中' : payment?.state === 'paid' ? '正在同步订单状态' : '正在模拟付款'
      detail = cancelled || payment?.cancel_requested ? '服务器正在核实取消与支付结果，请以订单当前状态为准。' : payment?.state === 'paid' ? '付款记录已确认，正在读取本次订单的最新状态。' : '演示付款正在由服务器处理，无需扫码，请稍候。'
    } else {
      waiting = false
      title = success ? '支付成功' : order.status === 'cancelled' ? '订单已取消' : order.status === 'refunded' ? '订单已退款' : order.status === 'refund_pending' ? '订单退款处理中' : cancelled ? '订单取消核实中' : '订单售后处理中'
      detail = success ? '服务器已确认本次订单付款成功。' : '请以本次订单的最新状态和售后记录为准。'
    }
  }
  return <div ref={element} className="payment-feedback checkout-payment-feedback" role="status" aria-live="polite" aria-busy={waiting}>
    {success ? <svg className="payment-success-icon" viewBox="0 0 64 64" role="img" aria-label="支付成功"><circle cx="32" cy="32" r="30" /><path d="m18 32 9 9 19-20" /></svg>
      : <span className={waiting ? 'payment-wait-icon' : 'payment-neutral-icon'} aria-hidden="true">{waiting ? '' : '!'}</span>}
    <h3>{title}</h3><p>{detail}</p>
    {order && <p className="payment-order-number">订单号 {order.order_no}</p>}
    {(readError || attempt.phase === 'unknown' && error) && <p role="alert" className="safe-error">{readError || error}</p>}
    <div className="payment-feedback-actions">
      {attempt.phase === 'unknown' && <button type="button" disabled={busy} onClick={onRetry}>重试原结算请求</button>}
      {(readError || paymentMissing || payment?.state === 'review' || payment?.state === 'expired') && <button type="button" onClick={() => setRevision(value => value + 1)}>重新读取支付状态</button>}
      {order && <button type="button" onClick={() => onComplete(order.order_id)}>查看本次订单</button>}
      {attempt.phase === 'created' && <button type="button" className="subtle" onClick={onClose}>关闭</button>}
    </div>
  </div>
}
