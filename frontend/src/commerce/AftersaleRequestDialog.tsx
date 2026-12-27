import { useEffect, useId, useRef, useState } from 'react'
import { money } from '../components/ResultCards'
import { displayProductName } from '../components/resultFormatting'
import { CommerceError, confirmedAccessDenied } from './api'
import { normalizeAfterSaleText } from './aftersalesApi'
import type { AftersalesApi, AfterSaleReceipt, AfterSaleRecovery } from './aftersalesApi'
import type { PurchaseOrder } from './purchasingApi'
import { definiteAdmissionFailure, missingRecovery } from './recoveryErrors'
import { AftersaleDialog } from './AftersaleDialog'
import { SuccessNotice } from './SuccessNotice'
import { ProductThumbnail } from './ProductPhoto'

// The workspace owns recovery, so closing this dialog never discards an uncertain write.
export function AftersaleRequestDialog({ order, api, recovery, onClose, onViewDetails, onForbidden, onSubmitted }: {
  order: PurchaseOrder; api: AftersalesApi; recovery: Map<string, AfterSaleRecovery>;
  onClose: () => void; onViewDetails: (caseId?: string) => void; onForbidden: () => void
  onSubmitted?: (receipt: AfterSaleReceipt) => void
}) {
  const customerPending = () => [...recovery.values()].filter(p => !p.merchant)
  const [pending, setPending] = useState(customerPending)
  const original = pending.find(p => p.action === 'create' && p.orderId === order.order_id)
  const [reason, setReason] = useState(() => original && 'reason' in original.body ? original.body.reason : '')
  const [confirmed, setConfirmed] = useState(false), [busy, setBusy] = useState(false)
  const [error, setError] = useState(''), [result, setResult] = useState<AfterSaleReceipt | null>(null)
  const [visible, setVisible] = useState(() => document.visibilityState !== 'hidden')
  const write = useRef<AbortController | null>(null), reasonHint = useId()
  const blocked = busy || pending.length > 0 || !visible, normalized = normalizeAfterSaleText(reason)
  useEffect(() => {
    const change = () => {
      setVisible(document.visibilityState !== 'hidden')
      if (document.visibilityState === 'hidden' && write.current) {
        write.current.abort(); write.current = null; setBusy(false)
        setError('暂时无法确认申请结果，已保留原请求。请查询并恢复，勿重复申请。')
      }
    }
    document.addEventListener('visibilitychange', change)
    return () => { write.current?.abort(); document.removeEventListener('visibilitychange', change) }
  }, [])
  async function execute(value: AfterSaleRecovery, recover = false) {
    if (write.current || document.visibilityState === 'hidden' || result || !recover && customerPending().length) return
    const controller = new AbortController(); write.current = controller
    recovery.set(value.body.client_request_id, value); setPending(customerPending()); setBusy(true); setError(''); setConfirmed(false)
    let stage = recover ? 'read' : 'submit'
    try {
      let receipt: AfterSaleReceipt | null = null
      if (recover) {
        try { receipt = await api.recover(value, controller.signal) }
        catch (cause) { if (!missingRecovery(cause, 'PURCHASE_NOT_FOUND')) throw cause }
      }
      if (controller.signal.aborted) return
      if (!receipt) { stage = 'submit'; receipt = await api.submit(value, controller.signal) }
      if (controller.signal.aborted) return
      recovery.delete(value.body.client_request_id); setPending(customerPending()); setResult(receipt)
      onSubmitted?.(receipt)
    } catch (cause) {
      if (controller.signal.aborted) return
      const rejected = stage === 'submit' && definiteAdmissionFailure(cause)
      if (rejected) { recovery.delete(value.body.client_request_id); setPending(customerPending()) }
      const message = cause instanceof CommerceError ? cause.message : '网络连接中断。'
      setError(rejected ? `申请提交失败：${message} 请核对后重新提交。` : `暂时无法确认申请结果：${message} 已保留原请求，请查询并恢复。`)
      if (confirmedAccessDenied(cause)) onForbidden()
    } finally {
      if (write.current === controller) { write.current = null; if (!controller.signal.aborted) setBusy(false) }
    }
  }
  return <AftersaleDialog open busy={busy} onClose={onClose} heading="申请整单售后">
    <p className="muted aftersale-request-order">订单编号：{order.order_no}</p>
    <section aria-label="申请商品" className="aftersale-request-products">
      {order.items.map(item => <div className="aftersale-product aftersale-request-product" key={item.product_id}>
        <ProductThumbnail product={item} /><div className="product-info"><h3>{displayProductName(item.name)}</h3><p className="muted">数量 × {item.quantity}</p><p className="muted">单价 {money(item.unit_price_minor, item.currency)}</p></div><strong>{money(item.line_total_minor, item.currency)}</strong>
      </div>)}
    </section>
    <div className="aftersale-request-total"><div><span>整单退款金额</span><p className="muted">共 {order.items.reduce((sum, item) => sum + item.quantity, 0)} 件商品</p></div><strong>{money(order.total_amount_minor, order.currency)}</strong></div>
    {busy && <p role="status" className="catalog-notice">正在确认售后申请，请勿重复提交…</p>}
    {error && <p role="alert" className="safe-error">{error}</p>}
    {result ? <section className="aftersale-request-result">
      <SuccessNotice eventKey={`aftersale:${result.case_id}`} title="售后申请提交成功" detail="等待商家人工审核。申请成功不代表退款已完成。" />
      <p>申请原因：{result.result.case.reason}</p>
      <div className="editor-actions"><button type="button" onClick={() => onViewDetails(result.case_id)}>查看售后详情</button><button type="button" className="primary" onClick={onClose}>完成</button></div>
    </section> : <>
      {!!pending.length && <section aria-label="售后待恢复请求" className="catalog-notice">
        <p>{original ? '原售后申请结果尚未确认，申请原因和请求编号已保留。仅在原请求不存在时，使用相同编号和内容恢复提交。' : '另有售后请求尚未确认，请先到售后记录恢复原请求，再申请本单。'}</p>
        {original ? <><p className="muted">请求编号 {original.body.client_request_id}</p><button type="button" disabled={busy || !visible} onClick={() => void execute(original, true)}>查询并恢复原售后请求</button></> : <button type="button" disabled={busy} onClick={() => onViewDetails()}>查看售后记录</button>}
      </section>}
      <form className="product-form aftersale-request-form" onSubmit={event => {
        event.preventDefault()
        if (!blocked && confirmed && normalized) void execute(api.creation(order.order_id, { client_request_id: crypto.randomUUID(), reason: normalized }))
      }}>
        <label>申请原因<textarea maxLength={500} required rows={3} value={reason} aria-describedby={reasonHint} disabled={blocked} onChange={event => { setReason(event.target.value); setConfirmed(false) }} /></label>
        <p id={reasonHint} className="muted">1–500 字，请勿输入换行或隐藏控制字符。提交后等待商家人工审核；未发货订单将暂停发货。</p>
        <label className="purchase-confirm"><input type="checkbox" disabled={blocked} checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />我已核对商品、数量和整单退款金额，确认提交人工审核</label>
        <div className="editor-actions"><button type="button" disabled={busy} onClick={onClose}>取消填写</button><button className="primary" disabled={blocked || !confirmed || !normalized}>{busy ? '正在提交…' : '确认提交售后申请'}</button></div>
      </form>
    </>}
  </AftersaleDialog>
}
