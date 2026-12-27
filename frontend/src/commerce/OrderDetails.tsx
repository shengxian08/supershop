import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { money } from '../components/ResultCards'
import { customerOrderStatus } from './purchaseState'
import { CommerceError } from './api'
import { AftersaleDialog } from './AftersaleDialog'
import { OrderProductLine } from './OrderProductLine'
import type { PurchaseOrder, PurchasingApi } from './purchasingApi'
import { AftersaleRequestDialog } from './AftersaleRequestDialog'
import { Aftersales } from './Aftersales'
import type { AftersalesApi, AfterSaleDetail, AfterSaleRecovery } from './aftersalesApi'
import './order-details.css'

export function OrderDetails({ id, api, onClose, onRead, liveOrder, aftersales }: {
  id: string; api: Pick<PurchasingApi, 'order'>; onClose: () => void; onRead?: (order: PurchaseOrder) => void
  liveOrder?: PurchaseOrder | null
  aftersales?: { api: AftersalesApi; recovery: Map<string, AfterSaleRecovery>; onForbidden: () => void; onCaseChanged?: (detail: AfterSaleDetail) => void }
}) {
  const [order, setOrder] = useState<PurchaseOrder | null>(null)
  const [loading, setLoading] = useState(true), [error, setError] = useState(''), [version, setVersion] = useState(0)
  const [child, setChild] = useState<{ kind: 'request' } | { kind: 'detail'; id: string } | null>(null)
  const [aftersaleNotice, setAftersaleNotice] = useState('')
  const content = useRef<HTMLDivElement>(null), aftersaleButton = useRef<HTMLButtonElement>(null)
  const childOrigin = useRef({ top: 0, left: 0 }), hadChild = useRef(false)
  const childOpen = child !== null
  const onCaseChanged = aftersales?.onCaseChanged
  useLayoutEffect(() => {
    if (childOpen) { hadChild.current = true; return }
    if (!hadChild.current) return
    hadChild.current = false
    queueMicrotask(() => {
      const node = content.current, button = aftersaleButton.current
      if (!node || !button?.isConnected) return
      const dialogs = [...document.querySelectorAll('dialog[open]')]
      if (dialogs.at(-1) !== node.closest('dialog')) return
      button.focus({ preventScroll: true })
      const body = node.parentElement
      if (body) { body.scrollTop = childOrigin.current.top; body.scrollLeft = childOrigin.current.left }
    })
  }, [childOpen])
  const caseChanged = useCallback((detail: AfterSaleDetail) => {
    const c = detail.case
    if (c.order_id !== id) return
    setOrder(old => {
      if (!old || old.order_id !== id) return old
      const known = old.aftersale
      if (known && (Date.parse(known.created_at) > Date.parse(c.created_at) || known.case_id === c.case_id && known.version > c.version)) return old
      return { ...old, status: c.order_status, aftersale: { case_id: c.case_id, status: c.status, version: c.version, created_at: c.created_at, ...(c.cancelled_before_dispatch || known?.case_id === c.case_id && known.cancelled_before_dispatch ? { cancelled_before_dispatch: true } : {}) } }
    })
    setAftersaleNotice('')
    onCaseChanged?.(detail)
  }, [id, onCaseChanged])
  const [origin] = useState(() => {
    const focus = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const positions: { node: HTMLElement; top: number; left: number }[] = []
    for (let node = focus?.parentElement; node; node = node.parentElement) positions.push({ node, top: node.scrollTop, left: node.scrollLeft })
    return { focus, positions, x: window.scrollX, y: window.scrollY }
  })
  useLayoutEffect(() => () => {
    // Native close restores focus first. Then restore the exact conversation
    // position, without stealing focus from a newly opened dialog.
    queueMicrotask(() => {
      if (document.querySelector('dialog[open]') || !origin.focus?.isConnected) return
      origin.focus.focus({ preventScroll: true })
      for (const { node, top, left } of origin.positions) if (node.isConnected) { node.scrollTop = top; node.scrollLeft = left }
      if (window.scrollX !== origin.x || window.scrollY !== origin.y) window.scrollTo(origin.x, origin.y)
    })
  }, [origin])
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true); setOrder(null); setError('')
    void api.order(id, controller.signal).then(value => {
      if (value.order_id !== id) throw new CommerceError(0, 'invalid')
      if (!controller.signal.aborted) { setOrder(value); onRead?.(value) }
    }).catch(cause => {
      if (!controller.signal.aborted) setError(cause instanceof CommerceError ? cause.message : '暂时无法读取订单，请重新核对。')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [api, id, version, onRead])
  const remote = liveOrder?.order_id === id ? liveOrder : null
  const localCase = order?.aftersale, remoteCase = remote?.aftersale
  const localNewer = localCase && (!remoteCase || Date.parse(localCase.created_at) > Date.parse(remoteCase.created_at) || localCase.case_id === remoteCase.case_id && localCase.version > remoteCase.version)
  const current = order?.order_id === id ? remote && !localNewer ? remote : order : null
  const pending = [...(aftersales?.recovery.values() ?? [])].find(value => !value.merchant && value.action === 'create' && value.orderId === id)
  function openChild(next: NonNullable<typeof child>) {
    if (!aftersales || !current || childOpen) return
    if (next.kind === 'request' && [...aftersales.recovery.values()].some(value => !value.merchant && value.orderId !== id)) {
      setAftersaleNotice('另有售后请求尚未确认，请先核对原申请，避免重复提交。'); return
    }
    const body = content.current?.parentElement
    childOrigin.current = { top: body?.scrollTop ?? 0, left: body?.scrollLeft ?? 0 }
    setAftersaleNotice(''); setChild(next)
  }
  const aftersaleStatus = current?.aftersale ? current.aftersale.status === 'refunded' ? '售后已完成' : current.aftersale.status === 'rejected' ? '售后已拒绝' : current.aftersale.status === 'withdrawn' ? '售后已撤回' : '售后处理中' : pending ? '售后结果待核实' : null
  return <><AftersaleDialog open busy={childOpen} heading="订单详情" onClose={onClose}
    actions={<button type="button" disabled={loading || childOpen} onClick={() => setVersion(value => value + 1)}>刷新订单详情</button>}>
    <div className="order-details" ref={content}>
      {loading && <p role="status">正在读取订单详情…</p>}
      {error && <div role="alert" className="safe-error"><p>{error}</p><button type="button" onClick={() => setVersion(value => value + 1)}>重新读取订单</button></div>}
      {current && <>
        <div className="order-details-heading"><h3>{current.order_no}</h3><span className="catalog-badge">{customerOrderStatus(current)}</span></div>
        <section aria-label="订单商品" className="order-details-products"><h3>商品明细</h3>
          {current.items.map(line => <article key={line.product_id}><OrderProductLine line={line} /><p className="muted">单价 {money(line.unit_price_minor, line.currency)} · SKU：{line.sku}</p></article>)}
        </section>
        <section aria-label="订单金额" className="order-details-total"><span>共 {current.items.reduce((sum, line) => sum + line.quantity, 0)} 件商品</span><div>订单合计 <strong>{money(current.total_amount_minor, current.currency)}</strong></div></section>
        <section aria-label="收货地址" className="order-details-address"><h3>收货地址</h3><p><strong>{current.shipping.recipient}</strong><span>{current.shipping.phone}</span></p>
          <p>{[current.shipping.country, current.shipping.region, current.shipping.city, current.shipping.address_line, current.shipping.postal_code].filter(Boolean).join(' ')}</p>
        </section>
        <p className="muted">创建于 {new Date(current.created_at).toLocaleString('zh-CN')}</p>
        {aftersales && (current.aftersale || ['paid', 'processing', 'shipped', 'delivered'].includes(current.status)) && <section className="order-details-aftersale" aria-label="订单售后">
          <div><h3>售后服务</h3>{aftersaleStatus && <span className="catalog-badge">{aftersaleStatus}</span>}</div>
          <button type="button" ref={aftersaleButton} disabled={childOpen} onClick={() => openChild(current.aftersale ? { kind: 'detail', id: current.aftersale.case_id } : { kind: 'request' })}>{current.aftersale ? '查看售后详情' : pending ? '核对售后申请' : '申请整单售后'}</button>
        </section>}
      </>}
      {aftersaleNotice && <p role="alert" className="safe-error">{aftersaleNotice}</p>}
      <div className="order-details-actions"><button type="button" className="primary" disabled={childOpen} onClick={onClose}>返回对话</button></div>
    </div>
  </AftersaleDialog>
    {child?.kind === 'request' && aftersales && current && <AftersaleRequestDialog order={current} api={aftersales.api} recovery={aftersales.recovery}
      onForbidden={aftersales.onForbidden} onClose={() => setChild(null)} onSubmitted={receipt => caseChanged(receipt.result)}
      onViewDetails={caseId => setChild(caseId ? { kind: 'detail', id: caseId } : null)} />}
    {child?.kind === 'detail' && aftersales && <Aftersales key={child.id} presentation="dialog" initialCaseId={child.id} merchant={false} api={aftersales.api} recovery={aftersales.recovery}
      onForbidden={aftersales.onForbidden} onCaseChanged={caseChanged} onClose={() => setChild(null)} />}
  </>
}
