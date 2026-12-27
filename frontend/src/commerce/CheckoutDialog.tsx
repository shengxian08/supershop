import { useEffect, useId, useRef } from 'react'
import { createPortal } from 'react-dom'
import { money } from '../components/ResultCards'
import { displayProductName } from '../components/resultFormatting'
import { ProductThumbnail } from './ProductPhoto'
import { AddressBook } from './AddressBook'
import { ShippingFields } from './ShippingFields'
import { PurchaseFeedback } from './PurchaseFeedback'
import { CheckoutPaymentFeedback } from './CheckoutPaymentFeedback'
import type { AddressBookApi } from './addressBookApi'
import type { PurchaseWorkspace } from './Purchasing'
import type { PaymentApi } from './paymentApi'
import './checkout-dialog.css'

export function CheckoutDialog({ open, active, model, addresses, payments, blocked, canCheckout, onClose, onComplete }: {
  open: boolean; active: boolean; model: PurchaseWorkspace; addresses?: AddressBookApi; payments?: PaymentApi
  blocked: boolean; canCheckout: boolean; onClose: () => void; onComplete: (orderId: string) => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const titleId = useId(), formId = useId()
  const shown = open && active
  useEffect(() => {
    const dialog = ref.current
    if (!shown || !dialog) return
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    dialog.showModal()
    return () => {
      if (dialog.open) dialog.close()
      document.body.style.overflow = overflow
    }
  }, [shown])
  const attempt = model.checkoutPaymentMode === 'synthetic_auto' ? model.checkoutAttempt : null
  const closeBlocked = attempt ? !!model.pending || attempt.phase === 'submitting' : blocked
  const close = () => { if (!closeBlocked) onClose() }
  const cart = model.cart
  return createPortal(<dialog ref={ref} className="checkout-dialog" aria-labelledby={titleId} aria-modal="true"
    onCancel={event => { event.preventDefault(); close() }}
    onKeyDown={event => {
      if (event.key !== 'Tab') return
      const controls = [...event.currentTarget.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], summary, [tabindex="0"]')]
        .filter(node => node.getClientRects().length > 0)
      const first = controls[0], last = controls.at(-1)
      if (event.shiftKey && document.activeElement === first && last) { event.preventDefault(); last.focus() }
      else if (!event.shiftKey && document.activeElement === last && first) { event.preventDefault(); first.focus() }
    }}
    onClick={event => {
      if (event.target !== event.currentTarget) return
      const bounds = event.currentTarget.getBoundingClientRect()
      if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) close()
    }}>
    <div className="checkout-shell">
      <header className="checkout-header"><div><h2 id={titleId}>确认订单</h2><p>{attempt ? '本次订单与模拟付款进度' : '核对商品与收货信息后提交'}</p></div>
        <button type="button" className="checkout-close" aria-label="返回订单" disabled={closeBlocked} onClick={close}>×</button></header>
      {shown && attempt ? <CheckoutPaymentFeedback key={attempt.requestId} attempt={attempt} readOrder={model.readOrderDetails}
        payments={payments} error={model.error} busy={model.busy} onRetry={() => void model.retry()} onClose={close} onComplete={onComplete} /> : <><div className="checkout-body">
        {shown && <section className="checkout-items" aria-label="结算商品"><h3>商品明细</h3>
          {cart?.items.map(line => <article className="checkout-item" key={line.product_id}>
            <div className="checkout-product"><ProductThumbnail product={line} /><div><h4>{displayProductName(line.name)}</h4>
              <p className="checkout-sku">{line.sku}</p><p>数量：{line.quantity} <span aria-hidden="true">·</span> 单价 {money(line.unit_price_minor, line.currency)}</p></div></div>
            <div className="checkout-subtotal"><small>小计</small><strong>{money(line.line_total_minor, line.currency)}</strong></div>
          </article>)}
          {!cart?.items.length && <p role="status">购物车暂无可结算商品，请返回核对。</p>}
        </section>}
        <section className="checkout-address" aria-label="收货与结算"><h3>收货地址</h3>
          {addresses && <AddressBook api={addresses} active={shown} blocked={blocked} onSelect={model.setShipping} />}
          {shown && <form id={formId} className="product-form" onSubmit={event => { event.preventDefault(); void model.checkout() }}>
            <ShippingFields disabled={blocked} value={model.shipping} onChange={model.setShipping} />
          </form>}
        </section>
        {shown && <PurchaseFeedback model={model} />}
      </div>
      {shown && <footer className="checkout-footer">
        <div className="checkout-total"><span>共 {cart?.items.reduce((sum, line) => sum + line.quantity, 0) ?? 0} 件商品</span>
          <span>订单合计 <strong>{cart?.currency && cart.total_amount_minor !== null ? money(cart.total_amount_minor, cart.currency) : '请重新核对报价'}</strong></span></div>
        <label className="checkout-confirm"><input type="checkbox" checked={model.confirmed} disabled={blocked || !canCheckout} onChange={event => model.setConfirmed(event.target.checked)} />我已核对商品、数量、金额和收货信息</label>
        <div className="checkout-actions"><button type="button" disabled={blocked} onClick={close}>返回修改</button>
          <button className="checkout-submit" type="submit" form={formId} disabled={blocked || !canCheckout || !model.confirmed}>{model.busy ? '正在提交…' : '确认提交订单'}</button></div>
      </footer>}</>}
    </div>
  </dialog>, document.body)
}
