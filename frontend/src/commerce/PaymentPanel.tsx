import { useCallback, useEffect, useRef, useState } from 'react'
import { money } from '../components/ResultCards'
import { CommerceError } from './api'
import { definitivePurchaseFailure, purchaseFailure } from './purchasingApi'
import type { PurchaseOrder } from './purchasingApi'
import { isWechatCode } from './paymentApi'
import type { PaymentApi, PaymentConfig, PaymentView } from './paymentApi'
import type { CheckoutPaymentMode } from './Purchasing'

const liveStates = ['creating', 'open', 'processing']
const labels = { creating: '正在生成微信付款码…', open: '等待微信扫码付款', processing: '微信正在处理付款，请稍候。', paid: '微信支付已确认到账。', expired: '支付已关闭，请以刷新后的订单状态为准。', review: '支付结果需要人工核实，请联系商家并提供订单号。' }
const syntheticLabels = { creating: '正在准备模拟付款…', open: '等待服务器确认模拟付款。', processing: '服务器正在处理模拟付款，请稍候。', paid: '服务器已确认模拟付款成功。', expired: '支付已关闭，请以刷新后的订单状态为准。', review: '支付结果需要人工核实，请联系商家并提供订单号。' }
const missing = (e: unknown) => e instanceof CommerceError && e.status === 404 && e.code === 'PAYMENT_NOT_FOUND'

export function PaymentPanel({ api, order, active, onSettled, onCancelOrder, onActivity, hideCancellation = false, mode = 'manual' }: {
  api: PaymentApi; order: PurchaseOrder; active: boolean; onSettled: () => void; onCancelOrder: () => void; onActivity?: (value: boolean) => void; hideCancellation?: boolean; mode?: Exclude<CheckoutPaymentMode, 'unavailable'>
}) {
  const synthetic = mode === 'synthetic_auto'
  const [expanded, setExpanded] = useState(false), [visible, setVisible] = useState(() => document.visibilityState !== 'hidden')
  const [config, setConfig] = useState<PaymentConfig | null>(null), [payment, setPayment] = useState<PaymentView | null>(null)
  const [ready, setReady] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState('')
  const [unknown, setUnknown] = useState(false), [cancelUnknown, setCancelUnknown] = useState(false), [now, setNow] = useState(Date.now)
  const lifetime = useRef<AbortController | null>(null), lock = useRef<AbortController | null>(null)
  const requestId = useRef<string | null>(null), currentPayment = useRef<PaymentView | null>(null)
  useEffect(() => { onActivity?.(busy || unknown || cancelUnknown) }, [busy, unknown, cancelUnknown, onActivity])
  useEffect(() => () => onActivity?.(false), [onActivity])
  const settled = useRef(''), callbacks = useRef({ onSettled, onCancelOrder })
  useEffect(() => { callbacks.current = { onSettled, onCancelOrder } }, [onSettled, onCancelOrder])
  useEffect(() => {
    const change = () => { setNow(Date.now()); setVisible(document.visibilityState !== 'hidden') }
    document.addEventListener('visibilitychange', change)
    return () => document.removeEventListener('visibilitychange', change)
  }, [])
  useEffect(() => {
    if (!expanded || !active || !visible) return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [expanded, active, visible])
  const accept = useCallback((value: PaymentView) => {
    if (value.order_id !== order.order_id || value.amount_minor !== order.total_amount_minor || value.currency !== order.currency
      || Date.parse(value.expires_at) > Date.parse(order.expires_at) || (value.code_url !== null && !isWechatCode(value.code_url))) throw new CommerceError(0, 'invalid')
    currentPayment.current = value; setPayment(value); requestId.current = null; setUnknown(false)
    if (value.cancel_requested || ['paid', 'expired', 'review'].includes(value.state)) setCancelUnknown(false)
    if (['paid', 'expired'].includes(value.state) && settled.current !== `${value.payment_id}:${value.state}`) {
      settled.current = `${value.payment_id}:${value.state}`; callbacks.current.onSettled()
    }
  }, [order.order_id, order.total_amount_minor, order.currency, order.expires_at])
  const read = useCallback(async (control: AbortController) => {
    try { const value = await api.get(order.order_id, control.signal); if (!control.signal.aborted) accept(value) }
    catch (cause) { if (!control.signal.aborted) { if (missing(cause)) { currentPayment.current = null; setPayment(null) } else throw cause } }
  }, [api, order.order_id, accept])
  useEffect(() => {
    if (!expanded || !active || !visible) return
    const control = new AbortController(); lifetime.current = control
    let timer: ReturnType<typeof setTimeout> | undefined
    async function poll(initial = false) {
      if (control.signal.aborted) return
      if (!initial && !(currentPayment.current && liveStates.includes(currentPayment.current.state)) && !requestId.current) { timer = setTimeout(() => void poll(), 4000); return }
      if (lock.current) { timer = setTimeout(() => void poll(), 4000); return }
      lock.current = control; setBusy(true); if (initial) setReady(false)
      try {
        if (initial) {
          const [c] = await Promise.all([api.config(control.signal), read(control)])
          if (!control.signal.aborted) setConfig(c)
        } else await read(control)
        if (!control.signal.aborted) { setReady(true); setError('') }
      } catch (cause) { if (!control.signal.aborted) { setReady(false); setError(purchaseFailure(cause)) } }
      finally {
        if (lock.current === control) { lock.current = null; setBusy(false) }
        if (!control.signal.aborted) timer = setTimeout(() => void poll(), 4000)
      }
    }
    void poll(true)
    return () => { control.abort(); clearTimeout(timer); if (lock.current === control) lock.current = null; lifetime.current = null }
  }, [api, read, expanded, active, visible])
  async function perform(kind: 'start' | 'query' | 'cancel' | 'cancelOrder') {
    const control = lifetime.current
    if (!control || control.signal.aborted || lock.current) return
    lock.current = control; setBusy(true); setError('')
    try {
      if (kind === 'start') {
        // An unknown POST may already exist. Recover it before replaying its UUID.
        if (requestId.current) await read(control)
        if (control.signal.aborted) return
        if (!currentPayment.current) {
          const id = requestId.current ?? crypto.randomUUID(); requestId.current = id; setUnknown(true)
          const value = await api.start(order.order_id, id, control.signal)
          if (!control.signal.aborted) accept(value)
        }
      } else if (kind === 'query') {
        if (!config) { const value = await api.config(control.signal); if (!control.signal.aborted) setConfig(value) }
        await read(control)
      }
      else {
        // Recheck even when the panel last saw no payment: another tab may start it.
        if (kind === 'cancelOrder') await read(control)
        if (control.signal.aborted) return
        if (currentPayment.current) {
          setCancelUnknown(true)
          const value = await api.cancel(order.order_id, control.signal)
          if (!control.signal.aborted) accept(value)
        } else callbacks.current.onCancelOrder()
      }
      if (!control.signal.aborted) setReady(true)
    } catch (cause) {
      if (!control.signal.aborted) {
        setReady(false)
        setError(purchaseFailure(cause))
        if (kind === 'start') {
          if (definitivePurchaseFailure(cause)) { requestId.current = null; setUnknown(false) }
          else setUnknown(true)
        }
      }
    } finally { if (lock.current === control) { lock.current = null; setBusy(false) } }
  }
  const expired = now >= Math.min(Date.parse(order.expires_at), payment ? Date.parse(payment.expires_at) : Infinity), cancelling = cancelUnknown || !!payment?.cancel_requested || !!order.cancellation_requested
  const qr = !synthetic && ready && active && visible && !cancelling && !expired && payment?.state === 'open' ? payment.code_url : null
  return <section className="payment-panel" aria-label={`${synthetic ? '模拟付款' : '微信支付'} ${order.order_no}`}>
    <button type="button" className="payment-toggle" aria-expanded={expanded} onClick={() => { setNow(Date.now()); setExpanded(v => !v) }}>{synthetic ? hideCancellation ? '模拟付款' : '模拟付款与订单取消' : hideCancellation ? '微信支付' : '微信支付与订单取消'}</button>
    {expanded && <div className="payment-content">
      <h4>{synthetic ? '模拟付款' : '微信扫码支付'}</h4><p className="payment-amount">{money(order.total_amount_minor, order.currency)}</p>
      <p className="muted">{synthetic ? '演示付款由服务器模拟处理。已有付款记录时仅核对原记录，无需重复发起。' : '请使用微信“扫一扫”完成付款。手机上浏览时，可在另一台设备打开本订单展示付款码。'}</p>
      <p className="muted">{synthetic ? '模拟付款沿用订单原有预留期限，不会延长 15 分钟库存预留。' : '付款码沿用订单原有预留期限，不会延长 15 分钟库存预留。'}</p>
      {error && <p role="alert" className="safe-error">{error}</p>}
      {!ready && !error && <p role="status">正在恢复支付状态…</p>}
      {config?.enabled === false && <p className="catalog-notice">{synthetic ? '本站暂时无法使用演示付款，请稍后重试。' : '本站尚未配置微信支付，请联系商家。'}</p>}
      {payment && <p role="status">{(synthetic ? syntheticLabels : labels)[payment.state]}</p>}
      {cancelling && <p className="catalog-notice">正在核实支付与关单结果，库存仍受保护。请勿重复付款；若已付款，以服务器核实结果为准。</p>}
      {qr && <PaymentQr code={qr} />}
      {expired && !payment && <p className="catalog-notice">订单预留时间已到，请刷新订单确认状态。</p>}
      {expired && payment && liveStates.includes(payment.state) && <p className="catalog-notice">{synthetic ? '订单付款期限已到，正在等待服务器核实支付与关单结果。' : '付款码有效期已到，正在等待服务器核实支付与关单结果。'}</p>}
      {payment?.failure_code && <p className="safe-error">{new CommerceError(0, payment.failure_code).message}</p>}
      <div className="editor-actions">
        {!cancelling && ready && !payment && !unknown && config?.enabled && !expired && order.currency === 'CNY' && order.total_amount_minor > 0 && <button className="primary" disabled={busy} onClick={() => void perform('start')}>{synthetic ? '开始模拟付款' : '生成微信付款码'}</button>}
        {unknown && !cancelling && <button disabled={busy} onClick={() => void perform('start')}>恢复并重试原支付请求</button>}
        {(payment || error) && <button disabled={busy} onClick={() => void perform('query')}>查询支付结果</button>}
        {!hideCancellation && ready && !payment && !unknown && <button disabled={busy} onClick={() => void perform('cancelOrder')}>取消未付款订单</button>}
        {!hideCancellation && ready && payment && liveStates.includes(payment.state) && !payment.cancel_requested && <button disabled={busy} onClick={() => void perform('cancel')}>{cancelUnknown ? '重试核实取消请求' : '取消订单并核实支付'}</button>}
      </div>
    </div>}
  </section>
}

function PaymentQr({ code }: { code: string }) {
  const [image, setImage] = useState<{ code: string; data: string } | null>(null), [failed, setFailed] = useState(false)
  useEffect(() => {
    let alive = true
    if (isWechatCode(code)) void import('qrcode').then(qr => qr.toDataURL(code, { width: 256, margin: 4, errorCorrectionLevel: 'M' }))
      .then(data => { if (alive) setImage({ code, data }) }).catch(() => { if (alive) setFailed(true) })
    return () => { alive = false }
  }, [code])
  return <div className="payment-qr">{image?.code === code ? <img src={image.data} alt="微信支付付款二维码" width={256} height={256} />
    : <p>{failed ? '付款码暂时无法显示，请收起并重新打开支付面板。' : '正在绘制付款码…'}</p>}<p>微信扫一扫 · 安全支付</p></div>
}
